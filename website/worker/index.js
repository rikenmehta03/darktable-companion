import {createGallery} from "./gallery.js";
import bootstrap from "./native-tools.json" with {type:"json"};

const protocol = "2026-07-28";
const maxJpeg = 1024 * 1024;
const keyPattern = /^[a-z0-9][a-z0-9-]{0,95}$/;
const jobPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const newOnly = { etagDoesNotMatch: "*" };
const driveWorkflow = "For a Canon RAW in Google Drive, find the requested original and use Google Drive fetch with download_raw_file=true and include_base64=false. Pass its file_uri object as drive_file to upload_cr3. For a chat attachment, use the file input. If the import is queued, retrieve its preview with preview_photo(job_id). Continue editing with the returned imgid.";
const reviewWorkflow = "For editing requests, inspect intermediate previews yourself and refine the same imgid. When the round is complete, show just the latest preview and ask once whether the user is happy with the edit. Wait for feedback before exporting a new edit. Export an approved result only when requested. For preview-only requests, simply show the image.";
const maskWorkflow = "For a selective edit, inspect the current preview and list_masks. If needed, use ai_segment with normalized points, inspect the pink overlay and refine with ai_refine_mask. Use apply_mask with native module settings. Keep the overlay internal unless requested. To revise a local edit, reuse its imgid, mask_id, operation and multi_priority from list_masks. For a queued call, use preview_photo(job_id) instead of resubmitting.";
const textEncoder = new TextEncoder();
// Filled by scripts/package-worker.py for the deployed, single-file Worker.
const pluginZipBase64 = "";
const galleryAssets = {};
const page = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Library · Darkroom Companion</title><meta name="theme-color" content="#121514">
<link rel="stylesheet" href="/gallery.css"><script defer src="/gallery.js"></script>
</head><body><div id="library"><p class="loading">Loading your library…</p></div>
<noscript>Turn on JavaScript to browse the gallery. <a href="/upload">Import a photo</a></noscript></body></html>`;

const schema = (properties = {}, required = []) => ({type:"object", properties, required, additionalProperties:false});
const keyField = {type:"string", pattern:keyPattern.source};
const titleField = {type:"string", minLength:1, maxLength:100};
function tool(name, description, inputSchema, readOnlyHint) {
  return {name, description, inputSchema, annotations:{readOnlyHint, destructiveHint:false, idempotentHint:true, openWorldHint:false}};
}
class InputError extends Error {
  constructor(message, status=400) { super(message); this.status=status; }
}
const expect = (condition, message, status) => { if (!condition) throw new InputError(message,status); };
const json = (value,status=200) => Response.json(value,{status,headers:{"cache-control":"no-store"}});
const textBlock = text => ({type:"text",text});
const jsonContent = value => ({content:[textBlock(JSON.stringify(value))]});
function fields(obj, allowed, required=allowed) {
  expect(obj && typeof obj==="object" && !Array.isArray(obj),"Expected an object.");
  expect(Object.keys(obj).every(k=>allowed.includes(k)) && required.every(k=>Object.hasOwn(obj,k)),"Unexpected or missing fields.");
}
function label(value, byteLimit) {
  expect(typeof value==="string","Expected text.");
  const clean=value.trim().normalize("NFC");
  expect(clean && !/[\x00-\x1f\x7f]/.test(clean) && textEncoder.encode(clean).length<=byteLimit,"Text is empty, too long, or contains control characters.");
  return clean;
}
function versionKey(value) {
  expect(typeof value==="string" && keyPattern.test(value),"Invalid version key.");
  return value;
}
function jobId(value) {
  expect(typeof value==="string" && jobPattern.test(value),"Invalid job ID.");
  return value;
}
async function bodyJSON(request, limit) {
  expect(request.headers.get("content-type")?.toLowerCase().startsWith("application/json"),"Expected application/json.",415);
  expect(Number(request.headers.get("content-length")||0)<=limit,"Request is too large.",413);
  expect(request.body,"Expected a JSON request.");
  const reader=request.body.getReader(), chunks=[];
  let size=0;
  while (true) {
    const {done,value}=await reader.read();
    if (done) break;
    size+=value.byteLength;
    if (size>limit) { await reader.cancel(); throw new InputError("Request is too large.",413); }
    chunks.push(value);
  }
  const bytes=new Uint8Array(size);
  let offset=0;
  for (const chunk of chunks) { bytes.set(chunk,offset); offset+=chunk.length; }
  try { return JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(bytes)); }
  catch { throw new InputError("Invalid JSON."); }
}
async function digest(bytes) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
}
const hex = bytes => Array.from(bytes,n=>n.toString(16).padStart(2,"0")).join("");
async function authorizedWorker(request,env) {
  if (!env.WORKSTATION_KEY || env.WORKSTATION_KEY.length<24) return false;
  const header=request.headers.get("authorization")||"";
  if (!header.startsWith("Bearer ") || header.length>512) return false;
  const [a,b]=await Promise.all([digest(textEncoder.encode(header.slice(7))),digest(textEncoder.encode(env.WORKSTATION_KEY))]);
  let diff=0; for (let i=0;i<a.length;i++) diff|=a[i]^b[i];
  return diff===0;
}
function decodePreview(s) {
  expect(typeof s==="string" && s.length<=4*Math.ceil(maxJpeg/3) && /^[a-z\d+/]+={0,2}$/i.test(s),"Expected a JPEG preview of at most 1 MiB.");
  let raw;
  try { raw=atob(s); } catch { throw new InputError("Invalid image encoding."); }
  expect(raw.length>=4 && raw.length<=maxJpeg && raw.startsWith("\xff\xd8\xff") && raw.endsWith("\xff\xd9"),"Expected a complete JPEG preview.");
  return Uint8Array.from(raw,c=>c.charCodeAt(0));
}
function encodePreview(bytes) {
  let raw="";
  for(let i=0;i<bytes.length;i+=16384) raw+=String.fromCharCode(...bytes.subarray(i,i+16384));
  return btoa(raw);
}
const versionPath = key => "versions/"+key;
const queuePath = id => "queue/"+id;
const donePath = id => "done/"+id;
function summary(obj) {
  return {key:obj.key.slice("versions/".length), title:decodeURIComponent(obj.customMetadata.title),photo:decodeURIComponent(obj.customMetadata.photo)};
}
async function putVersion(bucket,key,body) {
  fields(body,["title","photo","preview"]);
  const title=label(body.title,100), photo=label(body.photo,160);
  expect(!/[\\/]/.test(photo),"Supply a filename only.");
  const preview=decodePreview(body.preview);
  const metadata={title:encodeURIComponent(title),photo:encodeURIComponent(photo),sha256:hex(await digest(preview))};
  const name=versionPath(key);
  const put=await bucket.put(name,preview,{onlyIf:newOnly,customMetadata:metadata,httpMetadata:{contentType:"image/jpeg"}});
  if (!put) {
    const prior=await bucket.head(name);
    expect(prior && Object.entries(metadata).every(([k,v])=>prior.customMetadata[k]===v),"That key already belongs to a different version.",409);
  }
  return {ok:true,key};
}
async function listVersions(bucket,cursor) {
  const page=await bucket.list({prefix:"versions/",limit:50,include:["customMetadata"],...(cursor?{cursor}:{})});
  return {versions:page.objects.map(summary),cursor:page.truncated?page.cursor:null};
}
const normalize = s => s.normalize("NFC").trim().toLowerCase().replace(/\s+/g," ");
async function resolveVersion(bucket,query) {
  const lookup=normalize(query);
  if (keyPattern.test(lookup)) {
    const exact=await bucket.head(versionPath(lookup));
    if (exact) return summary(exact);
  }
  let match,cursor;
  do {
    const page=await listVersions(bucket,cursor);
    for (const version of page.versions) {
      const {title,photo}=version;
      const stem=photo.replace(/\.[^.]+$/,"");
      const aliases=[title,photo,stem];
      for (const f of [photo,stem]) for (const sep of [" "," / ",", "]) aliases.push(f+sep+title);
      if (!aliases.some(v=>normalize(v)===lookup)) continue;
      expect(!match,"Multiple versions match. Use an exact key from list_versions.",409);
      match=version;
    }
    cursor=page.cursor;
  } while (cursor);
  expect(match,"No matching version. Use list_versions to see available photos.",404);
  return match;
}
async function requestId(source,stops,title) {
  const hash=await digest(textEncoder.encode(JSON.stringify([source,stops,title])));
  hash[6]=(hash[6]&15)|0x80; hash[8]=(hash[8]&63)|0x80;
  const h=hex(hash.slice(0,16));
  return [h.slice(0,8),h.slice(8,12),h.slice(12,16),h.slice(16,20),h.slice(20)].join("-");
}
async function statusOf(bucket,id) {
  const done=await bucket.get(donePath(id));
  if(done) return {job_id:id,...await done.json()};
  if(await bucket.head(queuePath(id))) return {job_id:id,state:"queued"};
  // A completion can land between the two reads.
  const finished=await bucket.get(donePath(id));
  expect(finished,"Unknown edit request.",404);
  return {job_id:id,...await finished.json()};
}
async function enqueue(bucket,args) {
  fields(args,["source_key","stops","new_title"]);
  const source=versionKey(args.source_key), title=label(args.new_title,100), stops=args.stops;
  expect(Number.isFinite(stops) && stops>0 && stops<=2,"Choose a foreground lift greater than 0 and at most 2 stops.");
  expect(await bucket.head(versionPath(source)),"Unknown source version.",404);
  const id=await requestId(source,stops,title);
  if (!await bucket.head(donePath(id))) {
    await bucket.put(queuePath(id),JSON.stringify({id,source_key:source,stops,new_title:title}),{onlyIf:newOnly});
  }
  return statusOf(bucket,id);
}
async function nextJob(bucket) {
  let cursor;
  do {
    const page=await bucket.list({prefix:"queue/",limit:100,...(cursor?{cursor}:{})});
    for(const entry of page.objects) {
      const id=entry.key.slice("queue/".length);
      if (await bucket.head(donePath(id))) { await bucket.delete(entry.key); continue; }
      const request=await bucket.get(entry.key);
      if(request) return {job:await request.json()};
    }
    cursor=page.truncated?page.cursor:null;
  } while(cursor);
  return {job:null};
}
async function finishJob(bucket,id,body) {
  const success=body?.ok===true;
  fields(body,success?["ok","version_key"]:["ok","error"]);
  expect(typeof body.ok==="boolean","Expected an edit outcome.");
  const errorCode=success?null:label(body.error,240);
  const publicErrors={
    "source unavailable":"The source version is unavailable on the workstation.",
    "no foreground filter":"The source has no supported foreground filter.",
    "render failed":"Darktable could not render this version."
  };
  const result=success?{state:"completed",version_key:versionKey(body.version_key)}:
    {state:"failed",error:Object.hasOwn(publicErrors,errorCode)?publicErrors[errorCode]:"The workstation could not complete the edit."};
  if(success) {
    expect(result.version_key===id,"The result key must equal the job ID.",409);
    expect(await bucket.head(versionPath(result.version_key)),"Upload the result preview before finishing.",409);
  }
  if (await bucket.head(queuePath(id))) await bucket.put(donePath(id),JSON.stringify(result),{onlyIf:newOnly});
  const done=await bucket.get(donePath(id)); expect(done,"Unknown edit request.",404);
  const recorded=await done.json(); expect(JSON.stringify(recorded)===JSON.stringify(result),"This edit already has a different outcome.",409);
  await bucket.delete(queuePath(id));
  return {ok:true};
}
async function callTool(bucket,name,args) {
  switch(name) {
    case "list_versions": {
      fields(args,["cursor"],[]); return jsonContent(await listVersions(bucket,args.cursor===undefined?null:label(args.cursor,2048)));
    }
    case "show_version": {
      fields(args,["query"]); const v=await resolveVersion(bucket,label(args.query,320));
      const obj=await bucket.get(versionPath(v.key));
      expect(obj,"The version is unavailable.",404);
      return {content:[textBlock(JSON.stringify(v)),{type:"image",mimeType:"image/jpeg",data:encodePreview(new Uint8Array(await obj.arrayBuffer()))}]};
    }
    case "lighten_foreground": return jsonContent(await enqueue(bucket,args));
    case "edit_status": fields(args,["job_id"]);return jsonContent(await statusOf(bucket,jobId(args.job_id)));
    default: throw new InputError("Unknown tool.",404);
  }
}
async function rpc(request,env,waitMs) {
  const msg=await bodyJSON(request,1024*1024);
  const fail=(code,message)=>json({jsonrpc:"2.0",id:msg?.id??null,error:{code,message}});
  if(!msg || msg.jsonrpc!=="2.0" || typeof msg.method!=="string") return fail(-32600,"Invalid request");
  if(msg.method.startsWith("notifications/") && msg.id===undefined) return new Response(null,{status:202});
  let result;
  switch(msg.method) {
    case "server/discover": result={supportedVersions:[protocol],capabilities:{tools:{}}};break;
    case "initialize": result={protocolVersion:["2024-11-05","2025-03-26","2025-06-18","2025-11-25",protocol].includes(msg.params?.protocolVersion)?msg.params.protocolVersion:protocol,capabilities:{tools:{}},serverInfo:{name:"darkroom-companion",version:"1.2.0"},instructions:driveWorkflow+" "+reviewWorkflow+((await nativeTools(env.BUCKET)).some(t=>t.name==="ai_segment")?" "+maskWorkflow:"")};break;
    case "ping":result={};break;
    case "tools/list":result={tools:[...await nativeTools(env.BUCKET),...companionTools]};break;
    case "tools/call":
      if(!request.headers.get("oai-authenticated-user-id")) return json({error:"Sign in to your private Site to access photo versions."},401);
      try {
        const name=msg.params?.name,args=msg.params?.arguments??{};
        if(companionNames.has(name)) {
          result=await companionCall(request,env.BUCKET,name,args,waitMs);
        } else {
          const descriptor=(await nativeTools(env.BUCKET)).find(tool=>tool.name===name);
          if(descriptor) result=await relayTool(env.BUCKET,descriptor,args,waitMs);
          else if(name==="edit_status" && await env.BUCKET.head(jobKey(jobId(args.job_id)))){
            fields(args,["job_id"]);result=await nativeResult(env.BUCKET,args.job_id);
          } else result=await callTool(env.BUCKET,name,args);
        }
      }
      catch(err) {
        if(!(err instanceof InputError)) throw err;
        result={isError:true,content:[textBlock(err.message)]};
      }
      break;
    default:return fail(-32601,"Method not found");
  }
  return json({jsonrpc:"2.0",id:msg.id??null,result});
}
export function createWorker(waitMs=18000) { return {
  async fetch(request,env) {
    try {
      const path=new URL(request.url).pathname,method=request.method;
      if(method==="GET" && (path==="/gallery.js" || path==="/gallery.css")) {
        owner(request);
        return new Response(galleryAssets[path],{headers:{"content-type":path.endsWith(".js")?"application/javascript; charset=utf-8":"text/css; charset=utf-8","cache-control":"private, no-cache","x-content-type-options":"nosniff"}});
      }
      if(path.startsWith("/api/library/"))return await gallery.browser(request,env.BUCKET,path,method);
      if(path==="/" && method==="GET") return new Response(page,{headers:{"content-type":"text/html; charset=utf-8","cache-control":"no-store","content-security-policy":"default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'"}});
      if(path==="/status" && method==="GET") return json({service:"Darkroom Companion",preview_storage:env.BUCKET?"configured":"unavailable",workstation_access:env.WORKSTATION_KEY?"configured":"unavailable"});
      if(path==="/mcp") return method==="POST"?await rpc(request,env,waitMs):new Response(null,{status:405,headers:{allow:"POST"}});
      const browser=await bridgeRoute(request,env.BUCKET,path,method);
      if(browser)return browser;
      if(path.startsWith("/worker/")) {
        if(!await authorizedWorker(request,env)) return json({error:"Unauthorized."},401);
        if(path.startsWith("/worker/v2/"))return await workerV2(request,env.BUCKET,path,method);
        const matchVersion=/^\/worker\/versions\/([^/]+)$/.exec(path),matchJob=/^\/worker\/jobs\/([^/]+)\/finish$/.exec(path);
        if(method==="GET" && path==="/worker/next") return json(await nextJob(env.BUCKET));
        if(method==="PUT" && matchVersion) return json(await putVersion(env.BUCKET,versionKey(matchVersion[1]),await bodyJSON(request,4*Math.ceil(maxJpeg/3)+4096)));
        if(method==="POST" && matchJob) return json(await finishJob(env.BUCKET,jobId(matchJob[1]),await bodyJSON(request,2048)));
      }
      return json({error:"Not found."},404);
    } catch(err) {
      return err instanceof InputError?json({error:err.message},err.status):json({error:"The service could not complete the request."},500);
    }
  }
}; }
export default createWorker();

const MiB = 1024 * 1024;
const partBytes = 8 * MiB;
const maxUpload = 128 * MiB, maxExport = 512 * MiB;
const uploadTTL = 24 * 60 * 60 * 1000;
const supportedInput = /\.(cr3|dng|jpe?g|tiff?|dtstyle)$/i;
const uuidField = {type:"string",format:"uuid",description:"Companion request or upload ID."};
const fileField = {type:"object",properties:{download_url:{type:"string"},file_id:{type:"string"},mime_type:{type:"string"},file_name:{type:"string"}},required:["download_url","file_id"],additionalProperties:false};
const driveFileField = {...fileField,description:"The file_uri object returned by Google Drive for the original RAW.",properties:{...fileField.properties,mime_type:{type:["string","null"]},file_name:{type:["string","null"]}}};
const photoFields = {imgid:{type:"integer",minimum:1,description:"Current photo in the darktable catalog."},version_key:{...keyField,description:"Use a saved, immutable version instead of imgid."}};
const companionTools = [
  {...tool("upload_cr3","Open a Canon RAW and show its darktable starting preview. "+driveWorkflow+" Supply exactly one source.",schema({drive_file:driveFileField,file:{...fileField,description:"A photo attached in chat."},filename:{type:"string",description:"Original CR3 filename if missing from the file reference."},title:titleField}),false),_meta:{"openai/fileParams":["file"]}},
  {...tool("import_photo","Import an attached photo or finish a Companion upload by ID. For a Canon RAW in Google Drive use upload_cr3 with drive_file. A manual file picker is available when the user asks to choose a local file.",schema({file:fileField,upload_id:uuidField,manual_upload:{type:"boolean",description:"Set true only when the user asks for the private file picker."},filename:{type:"string",description:"Filename with extension when an attachment lacks a filename."},title:titleField}),false),_meta:{"openai/fileParams":["file"]}},
  tool("preview_photo","Inspect an edit by imgid, a saved preview by version_key or query, or a pending result by job_id. Use export_path to retrieve the private download for a native export. With no arguments list saved previews.",schema({
    ...photoFields,
    query:{type:"string",minLength:1,maxLength:320},
    job_id:uuidField,
    export_path:{type:"string",description:"Exact path returned by export_images. Retrieves the latest delivery at that path."},
    width:{type:"integer",minimum:1,maximum:2048,description:"Bounding width of a catalog preview."},
    height:{type:"integer",minimum:1,maximum:2048,description:"Bounding height of a catalog preview."}
  }),true),
  tool("export_photo","Deliver a requested full-size JPEG or 16-bit TIFF after review.",schema({
    ...photoFields,
    format:{type:"string",enum:["jpeg","tiff"]},
    include_location:{type:"boolean",description:"Include source coordinates when present. Defaults to false."},
    request_id:{...uuidField,description:"Reuse the same UUID to retry this delivery."}
  },["format"]),false)
];
const companionNames = new Set(companionTools.map(tool=>tool.name));
const catalogKey = "v2/native-tools.json";

async function nativeTools(bucket) {
  // The release includes an exact tools/list response for first publication.
  // The connected workstation supplies the active catalog, even across restarts.
  const catalog = await getJson(bucket,catalogKey) ?? bootstrap;
  return catalog.tools;
}

async function syncTools(request,bucket) {
  const catalog=await bodyJSON(request,MiB);
  expect(Array.isArray(catalog?.tools) && catalog.tools.length,"Expected a nonempty native tool catalog.");
  const names=new Set(companionNames);
  for(const tool of catalog.tools) {
    expect(typeof tool?.name==="string" && tool.name.length && tool.inputSchema?.type==="object","Invalid darktable tool descriptor.");
    expect(!names.has(tool.name),"Duplicate or reserved tool name.");
    names.add(tool.name);
  }
  await bucket.put(catalogKey,JSON.stringify(catalog));
  return json({ok:true});
}
const uploadKey = id => "v2/uploads/"+id+"/info";
const uploadPart = (id,i) => "v2/uploads/"+id+"/parts/"+i;
const exportKey = (id,index) => "v2/exports/"+id+"/"+index+"/info";
const exportPart = (id,index,i) => "v2/exports/"+id+"/"+index+"/parts/"+i;
const jobKey = id => "v2/jobs/"+id;
const resultKey = id => "v2/results/"+id;
const queueKey = (job) => "v2/pending/"+String(job.created).padStart(16,"0")+"-"+job.id;

function safeFilename(value) {
  const name=label(value,160);
  expect(!/[\\/]/.test(name) && !name.startsWith("."),"Supply a filename without directories.");
  return name;
}
function intBetween(value,min,max,message) {
  expect(Number.isSafeInteger(value) && value>=min && value<=max,message);
  return value;
}
function oneSelector(args) {
  expect(Object.hasOwn(args,"imgid") !== Object.hasOwn(args,"version_key"),"Choose one catalog imgid or saved version_key.");
  if("imgid" in args) intBetween(args.imgid,1,2147483647,"Invalid catalog imgid.");
  else versionKey(args.version_key);
}
function owner(request) {
  expect(Boolean(request.headers.get("oai-authenticated-user-id")),"Sign in to your private Companion site.",401);
}
function browserWrite(request) {
  owner(request);
  expect(request.headers.get("origin")===new URL(request.url).origin,"Open the upload page on your private Companion site.",403);
}
async function getJson(bucket,key) {
  return (await bucket.get(key))?.json();
}
async function queueNative(bucket,name,args,id=crypto.randomUUID(),native=false) {
  const known=await getJson(bucket,jobKey(id));
  if(known) {
    expect(known.tool===name && JSON.stringify(known.arguments)===JSON.stringify(args),"This request ID already identifies another operation.",409);
    if(!await bucket.head(resultKey(id))) await bucket.put(queueKey(known),"",{onlyIf:newOnly});
    return id;
  }
  const job={id,tool:name,arguments:args,created:Date.now(),...(native?{native:true}:{})};
  const stored=await bucket.put(jobKey(id),JSON.stringify(job),{onlyIf:newOnly});
  if(!stored) return queueNative(bucket,name,args,id,native);
  await bucket.put(queueKey(job),"",{onlyIf:newOnly});
  return id;
}
async function nextNative(bucket) {
  let cursor;
  do {
    const page=await bucket.list({prefix:"v2/pending/",limit:32,...(cursor?{cursor}:{})});
    for(const entry of page.objects) {
      const id=entry.key.slice(-36);
      const job=await getJson(bucket,jobKey(id));
      if(await bucket.head(resultKey(id))) {
        // Resume an interrupted delivery after the result was committed.
        if(job) {
          const outcome=await getJson(bucket,resultKey(id));
          await finishDeliveryIndex(bucket,job,outcome);
          await gallery.record(bucket,job,outcome);
        }
        await bucket.delete(entry.key);
        continue;
      }
      if(job) {
        const {created,...queued}=job;
        return {job:queued};
      }
    }
    cursor=page.truncated?page.cursor:null;
  } while(cursor);
  return nextJob(bucket);
}
function validContent(content) {
  expect(Array.isArray(content) && content.length>0 && content.length<=64,"Invalid tool result.");
  for(const item of content) {
    if(item?.type==="text") {
      fields(item,["type","text"]); expect(typeof item.text==="string","Invalid text result.");
    } else {
      fields(item,["type","mimeType","data"]);
      expect(item.type==="image" && ["image/png","image/jpeg","image/webp"].includes(item.mimeType)
        && typeof item.data==="string" && /^[a-z\d+/]+={0,2}$/i.test(item.data),"Invalid image result.");
    }
  }
}
async function finishDeliveryIndex(bucket,job,outcome) {
  const {id}=job;
  if(job.native && outcome.downloads) {
    // Keep delivery links out of darktable's result. Index by submission time
    // so replay of an older completion cannot replace a newer download.
    for(const [index,item] of outcome.downloads.entries()) {
      const prefix=await deliveryPrefix(item.native_path);
      const order=String(Number.MAX_SAFE_INTEGER-job.created).padStart(16,"0");
      await bucket.put(prefix+order+"-"+id,JSON.stringify({id,index}),{onlyIf:newOnly});
    }
  }
}

async function finishNative(bucket,id,outcome) {
  const job=await getJson(bucket,jobKey(id));
  expect(job,"Unknown request.",404);
  if(job.native && outcome?.ok===true && "result" in outcome) {
    fields(outcome,["ok","result","downloads"],["ok","result"]);
    expect(Array.isArray(outcome.result?.content),"Missing native MCP content.");
    if(outcome.downloads) {
      expect(job.tool==="export_images" && Array.isArray(outcome.downloads) && outcome.downloads.length<=16,"Invalid delivery.");
      for(const [index,item] of outcome.downloads.entries()) {
        expect(typeof item?.native_path==="string" && item.native_path.length,"Missing export path.");
        expect(await bucket.head(exportKey(id,index)),"Finish the file transfer first.",409);
      }
    }
  } else if(outcome?.ok===true) {
    fields(outcome,["ok","content"]);validContent(outcome.content);
  } else {
    fields(outcome,["ok","error"]);expect(outcome.ok===false,"Invalid completion.");
    outcome.error=label(outcome.error,1024);
  }
  const serialized=JSON.stringify(outcome);
  if(!await bucket.put(resultKey(id),serialized,{onlyIf:newOnly})) {
    expect(JSON.stringify(await getJson(bucket,resultKey(id)))===serialized,"The request already has a different outcome.",409);
  }
  await finishDeliveryIndex(bucket,job,outcome);
  await gallery.record(bucket,job,outcome);
  await bucket.delete(queueKey(job));
  if(outcome.ok && !job.native) {
    const refs=[];
    if(job.tool==="import_photo") refs.push(job.arguments.upload_id);
    if(job.tool==="import_style" && job.arguments.path?.startsWith("upload:")) refs.push(job.arguments.path.slice(7));
    if(job.tool==="import_images") for(const path of job.arguments.paths||[]) if(path.startsWith("upload:")) refs.push(path.slice(7));
    for(const ref of new Set(refs)) {
      if(!jobPattern.test(ref))continue;
      const info=await getJson(bucket,uploadKey(ref));
      if(info) await clearParts(bucket,(i)=>uploadPart(ref,i),info.parts);
    }
  }
  return {ok:true};
}
async function nativeResult(bucket,id,wait=0) {
  const until=Date.now()+wait;
  while(true) {
    const outcome=await getJson(bucket,resultKey(id));
    if(outcome) {
      if(outcome.ok && outcome.result) return outcome.result;
      if(outcome.ok) {
        const status={job_id:id,state:"completed"};
        if(outcome.content.some(item=>item.type==="image")) status.next=reviewWorkflow;
        return {content:[textBlock(JSON.stringify(status)),...outcome.content]};
      }
      return {isError:true,content:[textBlock(JSON.stringify({job_id:id,state:"failed",error:outcome.error}))]};
    }
    if(Date.now()>=until) return jsonContent({job_id:id,state:"queued",next:"Call preview_photo with this job_id. The Ubuntu workstation processes requests in order."});
    await new Promise(resolve=>setTimeout(resolve,Math.min(500,until-Date.now())));
  }
}
async function openUpload(bucket,filename,size) {
  filename=safeFilename(filename);
  expect(supportedInput.test(filename),"Choose a CR3, DNG, JPEG, TIFF, or darktable style.");
  intBetween(size,1,maxUpload,"Choose a file no larger than 128 MiB.");
  const id=crypto.randomUUID(), info={id,filename,size,parts:Math.ceil(size/partBytes),created:Date.now()};
  await bucket.put(uploadKey(id),JSON.stringify(info),{onlyIf:newOnly});
  return info;
}
async function getUpload(bucket,id) {
  const info=await getJson(bucket,uploadKey(jobId(id)));
  expect(info,"Unknown upload.",404);
  if(info.created+uploadTTL<Date.now() && !await bucket.head(jobKey(id))) {
    await clearParts(bucket,i=>uploadPart(id,i),info.parts);
    await bucket.delete(uploadKey(id));
    throw new InputError("Upload expired. Select the file again.",410);
  }
  return info;
}
async function clearParts(bucket,key,parts) {
  if(parts)await bucket.delete(Array.from({length:parts},(_,i)=>key(i)));
}
async function bytesLimited(stream,limit) {
  expect(stream,"Missing file body.");
  const reader=stream.getReader(), chunks=[];
  let size=0;
  try {
    while(true) {
      const {value,done}=await reader.read();if(done)break;
      size+=value.byteLength;
      if(size>limit) {await reader.cancel();throw new InputError("Part exceeds its size limit.",413);}
      chunks.push(value);
    }
  } finally {reader.releaseLock();}
  const data=new Uint8Array(size);
  let at=0;for(const chunk of chunks){data.set(chunk,at);at+=chunk.length;}
  return data;
}
async function storePart(bucket,key,data) {
  const checksum=hex(await digest(data));
  const metadata={checksum,size:String(data.byteLength)};
  const put=await bucket.put(key,data,{onlyIf:newOnly,customMetadata:metadata});
  if(!put) expect((await bucket.head(key))?.customMetadata?.checksum===checksum,"An existing part has different bytes.",409);
}
async function putPart(request,bucket,key,size) {
  const declared=request.headers.get("content-length");
  expect(!declared || Number(declared)<=partBytes,"Part exceeds 8 MiB.",413);
  const data=await bytesLimited(request.body,partBytes);
  expect(data.byteLength>0 && (size===null || size===data.byteLength),"Unexpected file part length.");
  await storePart(bucket,key,data);
}
async function verifyParts(bucket,key,parts,size,exactLayout) {
  let total=0;
  for(let i=0;i<parts;i++) {
    const part=await bucket.head(key(i));
    expect(part,"Missing file part.",409);
    const length=Number(part.customMetadata.size);
    if(exactLayout && i<parts-1) expect(length===partBytes,"Incomplete file part.",409);
    total+=length;
  }
  expect(total===size,"Incomplete file size.",409);
}
function streamParts(bucket,key,parts) {
  let next=0, current;
  return new ReadableStream({
    async pull(controller) {
      while(true) {
        if(!current) {
          if(next>=parts){controller.close();return;}
          const obj=await bucket.get(key(next++));
          if(!obj){controller.error(new Error("File unavailable."));return;}
          current=(obj.body || new Response(await obj.arrayBuffer()).body).getReader();
        }
        const chunk=await current.read();
        if(chunk.done){current.releaseLock();current=null;continue;}
        controller.enqueue(chunk.value);return;
      }
    },
    async cancel(){if(current)await current.cancel();}
  });
}
function fileResponse(bucket,key,info,download) {
  const headers={"content-type":info.mime_type || "application/octet-stream","content-length":String(info.size),
    "x-upload-filename":encodeURIComponent(info.filename),"cache-control":"private, no-store","x-content-type-options":"nosniff"};
  if(download)headers["content-disposition"]="attachment; filename*=UTF-8''"+encodeURIComponent(info.filename).replace(/['()*]/g,c=>"%"+c.charCodeAt(0).toString(16));
  let stream=streamParts(bucket,key,info.parts);
  if(typeof FixedLengthStream!=="undefined") {
    const fixed=new FixedLengthStream(info.size);
    stream.pipeTo(fixed.writable).catch(()=>{});
    stream=fixed.readable;
  }
  return new Response(stream,{headers});
}
async function finalizeUpload(bucket,info,title) {
  const id=info.id;
  if(!await bucket.head(jobKey(id))) await verifyParts(bucket,i=>uploadPart(id,i),info.parts,info.size,true);
  let name="import_photo",args={upload_id:id,filename:info.filename};
  if(title)args.title=label(title,100);
  if(/\.dtstyle$/i.test(info.filename)){name="import_style";args={path:"upload:"+id};}
  await queueNative(bucket,name,args,id);
  return id;
}
const exportFormats={
  jpg:"image/jpeg",jpeg:"image/jpeg",png:"image/png",tif:"image/tiff",tiff:"image/tiff",webp:"image/webp",jxl:"image/jxl",avif:"image/avif",
  exr:"image/x-exr",pfm:"image/x-portable-floatmap",ppm:"image/x-portable-pixmap",j2k:"image/j2c",jp2:"image/jp2"
};
async function checkExportJob(bucket,id) {
  const job=await getJson(bucket,jobKey(id));
  expect(job && ["export_photo","export_images"].includes(job.tool),"Unknown export request.",404);
}
async function completeExport(request,bucket,id,index,args) {
  fields(args,["filename","parts","size","mime_type"]);
  const filename=safeFilename(args.filename), ext=filename.split(".").pop().toLowerCase();
  expect(Object.hasOwn(exportFormats,ext),"Unsupported output extension.");
  const size=intBetween(args.size,1,maxExport,"Exports may be up to 512 MiB per file.");
  const parts=intBetween(args.parts,1,64,"A file may have up to 64 parts.");
  await verifyParts(bucket,i=>exportPart(id,index,i),parts,size,false);
  const mime_type=exportFormats[ext];
  const info={filename,mime_type,parts,size};
  const key=exportKey(id,index),serialized=JSON.stringify(info);
  if(!await bucket.put(key,serialized,{onlyIf:newOnly})) expect(JSON.stringify(await getJson(bucket,key))===serialized,"Export already completed differently.",409);
  return {url:new URL("/downloads/"+id+"/"+index,request.url).href,filename,size};
}

function allowedAttachmentURL(input) {
  let url;
  try {url=new URL(input);} catch {throw new InputError("Invalid attachment link.");}
  expect(url.protocol==="https:" && !url.username && !url.password && !url.port && !url.hash,"Use a secure ChatGPT attachment.");
  const host=url.hostname.toLowerCase();
  expect(host.endsWith(".oaiusercontent.com") || host==="files.openai.com" ||
    (host==="chatgpt.com" && /^\/backend-api\/(?:estuary\/content|files\/)/.test(url.pathname)),
    "Use a file attached by ChatGPT, or open the private upload page.");
  return url.href;
}
async function importAttachment(bucket,args,cr3Only) {
  fields(args.file,["download_url","file_id","mime_type","file_name"],["download_url","file_id"]);
  label(args.file.file_id,1500);
  expect(Boolean(args.filename||args.file.file_name),"Include the original filename with its extension.");
  const supplied=args.filename||args.file.file_name;
  expect(typeof supplied==="string","Expected a filename.");
  const filename=safeFilename(supplied.trim().replace(/(\.cr3)\.bin$/i,"$1"));
  if(cr3Only)expect(/\.cr3$/i.test(filename),"Choose the original Canon .CR3 file from Drive or a ChatGPT attachment.");
  expect(supportedInput.test(filename),"Supply the original filename, including its extension.");
  if(args.title!==undefined)label(args.title,100);
  const url=allowedAttachmentURL(args.file.download_url);
  const attachmentId=await requestId("chatgpt-file",args.file.file_id,JSON.stringify([filename,args.title||""]));
  if(await bucket.head(jobKey(attachmentId)))return attachmentId;
  let source;
  // A fresh GET carries no inbound headers. Manual mode works across Workers
  // compatibility dates and lets us reject a redirect without contacting it.
  try {source=await fetch(url,{redirect:"manual"});}
  catch {throw new InputError("Companion could not reach the file host. Retry this import.",502);}
  if(!source.ok || !source.body) {
    await source.body?.cancel();
    if(source.type==="opaqueredirect" || (source.status>=300 && source.status<400))
      throw new InputError("The file host returned a redirect. Request a direct reference for the original file.");
    if([401,403,404,410].includes(source.status))
      throw new InputError("The file host denied access to this attachment. Fetch the original again from Drive, or refresh the chat attachment.");
    throw new InputError("The file host could not return this attachment (HTTP "+source.status+").",502);
  }
  const declared=source.headers.get("content-length"), max=maxUpload;
  if(declared)expect(Number(declared)<=max,"Choose a file no larger than 128 MiB.",413);
  const id=attachmentId, buf=new Uint8Array(partBytes), reader=source.body.getReader();
  let size=0, offset=0, parts=0;
  try {
    while(true) {
      const {done,value}=await reader.read();if(done)break;
      size+=value.byteLength;
      expect(size<=max,"Choose a file no larger than 128 MiB.",413);
      for(let at=0;at<value.byteLength;) {
        const n=Math.min(value.byteLength-at,partBytes-offset);
        buf.set(value.subarray(at,at+n),offset);offset+=n;at+=n;
        if(offset===partBytes) {await storePart(bucket,uploadPart(id,parts),buf);parts++;offset=0;}
      }
    }
    if(offset){await storePart(bucket,uploadPart(id,parts),buf.subarray(0,offset));parts++;}
    expect(size>0 && (!declared || source.headers.has("content-encoding") || Number(declared)===size),"Incomplete attachment.");
    const info={id,filename,size,parts,created:Date.now()};
    await bucket.put(uploadKey(id),JSON.stringify(info),{onlyIf:newOnly});
    await bucket.put(expiryKey(info),"",{onlyIf:newOnly});
    return await finalizeUpload(bucket,info,args.title);
  } catch(err) {
    await reader.cancel().catch(()=>{});
    // A concurrent retry may share verified immutable chunks. Keep them available
    // to that request and register interrupted transfers for later collection.
    if(!await bucket.head(uploadKey(id))) {
      const partial={id,filename,size,parts:Math.ceil(maxUpload/partBytes),created:Date.now()};
      await bucket.put(expiryKey(partial),JSON.stringify(partial),{onlyIf:newOnly});
    }
    throw err;
  } finally {reader.releaseLock();}
}
const expiryKey = info => "v2/expiry/"+String(info.created+uploadTTL).padStart(16,"0")+"-"+info.id;
async function expireUploads(bucket) {
  const page=await bucket.list({prefix:"v2/expiry/",limit:4});
  for(const item of page.objects) {
    const stamp=Number(item.key.slice(10,26)), id=item.key.slice(-36);
    if(stamp>Date.now())break;
    let info=await getJson(bucket,uploadKey(id));
    if(!info){ const marker=await bucket.get(item.key); try{info=await marker?.json();}catch{ /* empty marker for an already removed upload */ } }
    const pending=await bucket.head(jobKey(id)) && !await bucket.head(resultKey(id));
    if(info && !pending){await clearParts(bucket,i=>uploadPart(id,i),info.parts);await bucket.delete(uploadKey(id));}
    if(!pending){await bucket.delete(item.key);}
    else if(info) {
      const later={...info,created:Date.now()};
      await bucket.put(expiryKey(later),"",{onlyIf:newOnly});
      await bucket.delete(item.key);
    }
  }
}
async function deliveryPrefix(path) {
  const hash=hex(await digest(textEncoder.encode(path)));
  return "v2/delivery-index/"+hash+"/";
}

async function deliveredFile(request,bucket,path) {
  expect(typeof path==="string" && path.length,"Supply a path returned by export_images.");
  const page=await bucket.list({prefix:await deliveryPrefix(path),limit:1});
  expect(page.objects.length,"No completed delivery for that path.",404);
  const {id,index}=await getJson(bucket,page.objects[0].key);
  const item=(await getJson(bucket,resultKey(id)))?.downloads?.[index];
  expect(item?.native_path===path,"Delivery unavailable.",404);
  const url=new URL("/downloads/"+id+"/"+index,request.url).href;
  return jsonContent({downloads:[{filename:item.filename,size:item.size,url}]});
}

async function relayTool(bucket,descriptor,args,waitMs) {
  expect(args && typeof args==="object" && !Array.isArray(args),"Expected tool arguments.");
  const {name,inputSchema}=descriptor;
  // Older clients may still send a Companion retry token or a staged-upload
  // handle. Neither is added to the schemas returned by darktable.
  let requestedId;
  if("request_id" in args && !Object.hasOwn(inputSchema.properties??{},"request_id")) {
    requestedId=jobId(args.request_id);
    args={...args};
    delete args.request_id;
  }
  const staged=value=>typeof value==="string" && value.startsWith("upload:");
  const stagedImport=(name==="import_style" && staged(args.path)) ||
    (name==="import_images" && Array.isArray(args.paths) && args.paths.some(staged));
  const id=await queueNative(bucket,name,args,requestedId,!stagedImport);
  return nativeResult(bucket,id,waitMs);
}

async function companionCall(request,bucket,name,args,waitMs) {
  let id,requestedId;
  expect(args && typeof args==="object" && !Array.isArray(args),"Expected tool arguments.");
  if("request_id" in args) {
    expect(name==="export_photo","This tool does not take request_id.");
    requestedId=jobId(args.request_id);
    args={...args}; delete args.request_id;
  }
  if(name==="upload_cr3" || (name==="import_photo" && "file" in args)) {
    if(name==="upload_cr3") {
      fields(args,["drive_file","file","filename","title"],[]);
      expect(("file" in args)!==("drive_file" in args),"Provide the original Drive file_uri as drive_file or one chat attachment as file.");
      if("drive_file" in args) args={...args,file:args.drive_file};
    } else fields(args,["file","filename","title"],["file"]);
    await expireUploads(bucket);
    id=await importAttachment(bucket,args,name==="upload_cr3");
  } else if(name==="import_photo") {
    fields(args,["upload_id","filename","title","manual_upload"],[]);
    if("manual_upload" in args) expect(typeof args.manual_upload==="boolean","manual_upload must be a boolean.");
    if(args.manual_upload) {
      expect(!args.upload_id,"Choose either an existing upload or the manual file picker.");
      return jsonContent({upload_url:new URL("/upload",request.url).href,instructions:"Open the private upload page and choose a file. Use preview_photo to see the result."});
    }
    if(!args.upload_id) return jsonContent({state:"awaiting_file",instructions:driveWorkflow+" For the manual file picker, call import_photo with manual_upload=true when the user asks for it."});
    id=await finalizeUpload(bucket,await getUpload(bucket,args.upload_id),args.title);
  } else if(name==="preview_photo" || name==="export_photo") {
    const schema=companionTools.find(tool=>tool.name===name).inputSchema;
    fields(args,Object.keys(schema.properties),schema.required);
    if(name==="preview_photo" && !Object.keys(args).length)return callTool(bucket,"list_versions",{});
    if(name==="preview_photo" && "export_path" in args) {
      fields(args,["export_path"]);
      return deliveredFile(request,bucket,args.export_path);
    }
    if(name==="preview_photo" && ("job_id" in args || "query" in args)){
      expect(Object.keys(args).length===1,"Choose one preview, search query, or job.");
      if("query" in args)return callTool(bucket,"show_version",{query:label(args.query,320)});
      const lookup=jobId(args.job_id);
      if(await bucket.head(jobKey(lookup)))return nativeResult(bucket,lookup,waitMs);
      return callTool(bucket,"edit_status",{job_id:lookup});
    }
    oneSelector(args);
    if(args.include_location!==undefined)expect(typeof args.include_location==="boolean","include_location must be a boolean.");
    for(const field of ["width","height"]) if(args[field]!==undefined)intBetween(args[field],1,2048,"Preview bounds must be from 1 to 2048 pixels.");
    if(name==="preview_photo" && args.version_key){
      expect(!args.width && !args.height,"Use imgid to request a different preview size.");
      return callTool(bucket,"show_version",{query:args.version_key});
    }
    if(name==="export_photo")expect(["jpeg","tiff"].includes(args.format),"Choose jpeg or tiff.");
    id=await queueNative(bucket,name,args,requestedId);
  }
  return nativeResult(bucket,id,waitMs);
}

const uploadPage=`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Import a photo · Darkroom Companion</title><style>
:root{font-family:system-ui,sans-serif;color-scheme:dark;background:#181b1a;color:#edf0ec}body{margin:0;padding:clamp(1.5rem,8vw,8rem)}main{max-width:40rem}h1{font:normal clamp(2.5rem,7vw,4rem)/1.05 Georgia,serif}p{line-height:1.55}form{display:grid;gap:.9rem}label{font-weight:650}input,button{font:inherit;padding:.7rem;border-radius:.4rem;border:1px solid #77877d}button{background:#c3dcc9;color:#18241f;cursor:pointer;font-weight:600}button:disabled{opacity:.6}output{display:block;margin:1.5rem 0;overflow-wrap:anywhere}a{color:#b6d2c1}
</style><script defer src="/uploader.js"></script></head><body><main><h1>Import a photo</h1><p>Choose a CR3, DNG, JPEG, TIFF or darktable style up to 128 MiB. Ubuntu processes it in your private Companion library.</p><form id="form"><label for="file">Photo or style</label><input required type="file" id="file" accept=".cr3,.dng,.jpg,.jpeg,.tif,.tiff,.dtstyle"><label for="title">Version title (optional)</label><input id="title" maxlength="100"><button>Import</button></form><output id="status" role="status"></output><details hidden id="details"><summary>Import details</summary><p id="job"></p></details><a href="/">Back to library</a></main></body></html>`;
const uploader=`
const form=document.querySelector("#form"),status=document.querySelector("#status"),button=form.querySelector("button");
const details=document.querySelector("#details");
let active=0;
async function watch(job,name,style,sequence) {
  const prompt=style?"Ask Darkroom Companion to list or apply your imported style.":"In ChatGPT, ask Darkroom Companion to show “"+name+"”.";
  for(let i=0;i<30 && sequence===active;i++) {
    await new Promise(resolve=>setTimeout(resolve,2200));
    if(sequence!==active)return;
    try {
      const response=await fetch("/imports/"+job+"/status");
      if(!response.ok)break;
      const result=await response.json();
      if(sequence!==active)return;
      if(result.state==="completed"){status.textContent="Ready. "+prompt;return;}
      if(result.state==="failed"){status.textContent="Import failed. "+result.error;return;}
    } catch {break;}
  }
  if(sequence===active)status.textContent="Queued on your workstation. "+prompt+" The import details contain the tracking ID.";
}
async function send(path,method,body,binary=false) {
  const res=await fetch(path,{method,headers:{"Content-Type":binary?"application/octet-stream":"application/json"},body:binary?body:JSON.stringify(body)});
  if(!res.ok) {const message=await res.json().catch(()=>({}));throw new Error(message.error||"The upload failed. Please try again.");}
  return res.json();
}
form.addEventListener("submit",async(event)=>{
  event.preventDefault();if(button.disabled)return;
  const file=document.querySelector("#file").files[0];if(!file)return;
  const sequence=++active;details.hidden=true;button.disabled=true;status.textContent="Starting upload…";
  try {
    const info=await send("/imports","POST",{filename:file.name,size:file.size});
    for(let part=0,offset=0;offset<file.size;offset+=info.part_bytes,part++) {
      const end=Math.min(file.size,offset+info.part_bytes);
      await send("/imports/"+info.upload_id+"/"+part,"PUT",file.slice(offset,end),true);
      status.textContent="Uploaded "+Math.round(100*end/file.size)+"%.";
    }
    const title=document.querySelector("#title").value.trim();
    const job=await send("/imports/"+info.upload_id+"/complete","POST",title?{title}:{});
    status.textContent="Uploaded “"+file.name+"”. Waiting for darktable on your Ubuntu workstation…";
    document.querySelector("#job").textContent="Import ID: "+job.job_id;
    details.hidden=false;
    watch(job.job_id,title||file.name,file.name.toLowerCase().endsWith(".dtstyle"),sequence);
  } catch(err) {status.textContent=err.message;} finally {button.disabled=false;}
});`;
async function bridgeRoute(request,bucket,path,method) {
  const opts={"cache-control":"private, no-store","x-content-type-options":"nosniff"};
  if(path==="/darkroom-companion.zip" && method==="GET") {
    owner(request);
    expect(pluginZipBase64,"Build the Companion server to enable the plugin download.",503);
    const bytes=Uint8Array.from(atob(pluginZipBase64),char=>char.charCodeAt(0));
    return new Response(bytes,{headers:{...opts,"content-type":"application/zip","content-disposition":'attachment; filename="darkroom-companion.zip"'}});
  }
  if(path==="/upload" && method==="GET") {
    owner(request);
    return new Response(uploadPage,{headers:{...opts,"content-type":"text/html; charset=utf-8","content-security-policy":"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'"}});
  }
  if(path==="/uploader.js" && method==="GET") {
    owner(request);return new Response(uploader,{headers:{...opts,"content-type":"application/javascript; charset=utf-8"}});
  }
  if(path==="/imports" && method==="POST") {
    browserWrite(request);
    const args=await bodyJSON(request,1024);fields(args,["filename","size"]);
    await expireUploads(bucket);
    const info=await openUpload(bucket,args.filename,args.size);
    await bucket.put(expiryKey(info),"",{onlyIf:newOnly});
    return json({upload_id:info.id,part_bytes:partBytes},201);
  }
  const tracking=/^\/imports\/([^/]+)\/status$/.exec(path);
  if(tracking && method==="GET") {
    owner(request);
    const id=jobId(tracking[1]),job=await getJson(bucket,jobKey(id));
    expect(job && ["import_photo","import_style"].includes(job.tool),"Unknown import.",404);
    const result=await getJson(bucket,resultKey(id));
    return json({job_id:id,state:!result?"queued":result.ok?"completed":"failed",...(result && !result.ok?{error:result.error}:{})});
  }
  const upload=/^\/imports\/([^/]+)\/(complete|\d+)$/.exec(path);
  if(upload && ["PUT","POST"].includes(method)) {
    browserWrite(request);
    const info=await getUpload(bucket,upload[1]);
    if(upload[2]==="complete" && method==="POST") {
      const args=await bodyJSON(request,1024);fields(args,["title"],[]);
      const id=await finalizeUpload(bucket,info,args.title);
      return json({job_id:id,upload_id:id,state:"queued"});
    }
    expect(method==="PUT" && upload[2]!=="complete","Unknown upload operation.",405);
    const i=intBetween(Number(upload[2]),0,info.parts-1,"Invalid part index.");
    expect(!await bucket.head(jobKey(info.id)),"Upload already submitted.",409);
    await putPart(request,bucket,uploadPart(info.id,i),Math.min(partBytes,info.size-partBytes*i));
    return json({ok:true});
  }
  const download=/^\/downloads\/([^/]+)\/(\d+)$/.exec(path);
  if(download && method==="GET") {
    owner(request);
    const id=jobId(download[1]),index=intBetween(Number(download[2]),0,15,"Invalid export index.");
    const info=await getJson(bucket,exportKey(id,index));expect(info,"Export unavailable.",404);
    return fileResponse(bucket,i=>exportPart(id,index,i),info,true);
  }
  return null;
}
const gallery=createGallery({expect,json,bodyJSON,fields,owner,browserWrite,getJson,
  jobId,versionKey,versionPath,jobKey,resultKey,exportKey,exportPart,fileResponse,
  digest,hex,summary,queueNative,requestId});

async function workerV2(request,bucket,path,method) {
  if(path.startsWith("/worker/v2/gallery"))return gallery.worker(request,bucket,path,method);
  if(path==="/worker/v2/tools" && method==="PUT")return syncTools(request,bucket);
  if(path==="/worker/v2/tools" && method==="GET")return json({tools:await nativeTools(bucket)});
  if(path==="/worker/v2/next" && method==="GET") return json(await nextNative(bucket));
  const job=/^\/worker\/v2\/jobs\/([^/]+)(\/finish)?$/.exec(path);
  if(job) {
    const id=jobId(job[1]);
    if(method==="POST" && job[2])return json(await finishNative(bucket,id,await bodyJSON(request,8*MiB)));
    if(method==="GET" && !job[2]) {
      expect(await bucket.head(jobKey(id)),"Unknown request.",404);
      return json(await nativeResult(bucket,id));
    }
  }
  const asset=/^\/worker\/v2\/uploads\/([^/]+)$/.exec(path);
  if(asset && method==="GET") {
    const info=await getUpload(bucket,asset[1]);
    expect(await bucket.head(jobKey(info.id)) && await bucket.head(uploadPart(info.id,0)),"Upload unavailable or already imported.",404);
    return fileResponse(bucket,i=>uploadPart(info.id,i),info,false);
  }
  const exp=/^\/worker\/v2\/exports\/([^/]+)\/(\d+)\/(complete|\d+)$/.exec(path);
  if(exp) {
    const id=jobId(exp[1]),index=intBetween(Number(exp[2]),0,15,"Invalid export index.");
    await checkExportJob(bucket,id);
    if(exp[3]==="complete" && method==="POST")
      return json(await completeExport(request,bucket,id,index,await bodyJSON(request,1024)));
    if(method==="PUT" && exp[3]!=="complete"){
      const i=intBetween(Number(exp[3]),0,63,"Invalid part index.");
      await putPart(request,bucket,exportPart(id,index,i),null);
      return json({ok:true});
    }
  }
  return json({error:"Not found."},404);
}
