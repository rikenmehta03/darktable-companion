import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createWorker} from "./index.js";
const worker=createWorker(0);
const bootstrap=JSON.parse(readFileSync(new URL("./native-tools.json",import.meta.url),"utf8"));

class Bucket {
  constructor() { this.rows=new Map(); }
  async put(key,value,{onlyIf,customMetadata={}}={}) {
    if(onlyIf?.etagDoesNotMatch==="*" && this.rows.has(key)) return null;
    this.rows.set(key,{value,customMetadata});return this.head(key);
  }
  async head(key) {
    const row=this.rows.get(key);
    return row?{key,customMetadata:row.customMetadata}:null;
  }
  async get(key) {
    const row=this.rows.get(key);
    return row?{key,customMetadata:row.customMetadata,json:async()=>JSON.parse(row.value),arrayBuffer:async()=>Uint8Array.from(row.value).buffer}:null;
  }
  async list({prefix,limit,cursor}) {
    const keys=[...this.rows.keys()].filter(key=>key.startsWith(prefix) && (!cursor || key>cursor)).sort();
    // Keep provider pages short to exercise continuation.
    const selected=keys.slice(0,Math.min(limit,2));
    return {objects:await Promise.all(selected.map(k=>this.head(k))),truncated:keys.length>selected.length,cursor:selected.at(-1)};
  }
  async delete(key) { for(const name of Array.isArray(key)?key:[key]) this.rows.delete(name); }
}
function fixture(){
  const env={BUCKET:new Bucket(),WORKSTATION_KEY:"k".repeat(32)};
  async function api(method,path,body,headers={}){
    return worker.fetch(new Request("https://example.test"+path,{method,headers:{"content-type":"application/json",...headers},...(body===undefined?{}:{body:JSON.stringify(body)})}),env);
  }
  const service=(method,path,body)=>api(method,path,body,{authorization:"Bearer "+env.WORKSTATION_KEY});
  async function rpc(name,args={},identity=true) {
    return api("POST","/mcp",{jsonrpc:"2.0",id:1,method:"tools/call",params:{name,arguments:args}},identity?{"oai-authenticated-user-id":"test-owner"}:{});
  }
  async function tool(name,args) { return (await(await rpc(name,args)).json()).result; }
  function facts(result) { return JSON.parse(result.content[0].text); }
  // Tiny JPEG marker fixture exercises transport without using a photograph.
  const preview=btoa("\xff\xd8\xff\xe0\xff\xd9");
  const put=(key,title)=>service("PUT","/worker/versions/"+key,{title,photo:"synthetic.jpg",preview});
  return {api,service,rpc,tool,facts,preview,put,env};
}
test("MCP discovery works on the documented protocol; data calls require caller identity",async()=>{
  const {api,rpc,service}=fixture();
  for(const method of ["server/discover","tools/list"]) {
    const res=await api("POST","/mcp",{jsonrpc:"2.0",id:2,method});
    const msg=await res.json();assert.equal(msg.id,2);
    if(method==="tools/list"){
      const names=msg.result.tools.map(x=>x.name);
      assert.equal(names.length,bootstrap.tools.length+4);
      assert.equal(new Set(names).size,names.length);
      assert.deepEqual(msg.result.tools.slice(0,bootstrap.tools.length),bootstrap.tools);
      for(const name of ["list_images","render","get_history","export_images","import_photo","upload_cr3","export_photo","preview_photo"])assert.ok(names.includes(name));
      for(const old of ["list_versions","show_version","lighten_foreground","edit_status"])assert.ok(!names.includes(old));
      const file=msg.result.tools.find(x=>x.name==="import_photo");assert.deepEqual(file._meta["openai/fileParams"],["file"]);
      const cr3=msg.result.tools.find(x=>x.name==="upload_cr3");
      assert.deepEqual(cr3._meta["openai/fileParams"],["file"]);
      assert.deepEqual(cr3.inputSchema.required,[]);
      for(const source of ["file","drive_file"]) assert.deepEqual(cr3.inputSchema.properties[source].required,["download_url","file_id"]);
    }
    else assert.deepEqual(msg.result.supportedVersions,["2026-07-28"]);
  }
  assert.equal((await rpc("list_versions",{},false)).status,401);
  assert.equal((await api("GET","/worker/next")).status,401);
  assert.equal((await service("GET","/worker/next")).status,200);
  assert.equal((await api("GET","/mcp")).status,405);
});

test("only the workstation can replace native discovery, including previously unknown tools",async()=>{
  const {api,service,tool,facts}=fixture();
  const discover=async()=>{
    const response=await api("POST","/mcp",{jsonrpc:"2.0",id:3,method:"tools/list"});
    return (await response.json()).result.tools;
  };
  const helpers=(await discover()).slice(bootstrap.tools.length);
  const descriptor={
    name:"future_tool",description:"A new upstream operation.",
    inputSchema:{
      type:"object",
      properties:{request_id:{type:"integer"},options:{type:"object"}},
      required:["request_id"]
    },
    outputSchema:{type:"object",properties:{score:{type:"number"}}},
    annotations:{readOnlyHint:true},_meta:{revision:2}
  };
  const snapshot={tools:[descriptor]};
  assert.equal((await api("PUT","/worker/v2/tools",snapshot)).status,401);
  assert.equal((await service("PUT","/worker/v2/tools",snapshot)).status,200);
  for(const tools of [undefined,[{}],[descriptor,descriptor],[{...descriptor,name:"preview_photo"}]]) {
    assert.ok((await service("PUT","/worker/v2/tools",{tools})).status>=400);
  }
  assert.deepEqual(await discover(),[descriptor,...helpers]);
  assert.equal((await tool("list_modules",{})).isError,true);
  const args={request_id:17,options:{values:[false,null,0,"α"]}};
  const {job_id}=facts(await tool(descriptor.name,args));
  const {job}=await (await service("GET","/worker/v2/next")).json();
  assert.deepEqual(job,{id:job_id,tool:descriptor.name,arguments:args,native:true});
  const result={
    isError:true,content:[{type:"text",text:"Upstream error with /work/photos/example/photo.jpg"}],
    structuredContent:{score:0},_meta:{detail:"unchanged"}
  };
  const finish=await service("POST","/worker/v2/jobs/"+job_id+"/finish",{ok:true,result});
  assert.equal(finish.status,200);
  assert.deepEqual(await tool("preview_photo",{job_id}),result);
});

test("published versions are immutable, previews transfer exactly and ambiguous queries require a key",async()=>{
 const {tool,put,facts,preview}=fixture();
 for(const [key,title] of [["one","One"],["two","Night"],["zzz","Night"]])assert.equal((await put(key,title)).status,200);
 assert.equal((await put("one","One")).status,200);assert.equal((await put("one","Changed")).status,409);
 const page=facts(await tool("list_versions",{}));assert.equal(page.versions.length,2);
 const next=facts(await tool("list_versions",{cursor:page.cursor}));assert.deepEqual(next.versions.map(v=>v.key),["zzz"]);
 const image=await tool("show_version",{query:"Synthetic, ONE"});assert.deepEqual(image.content[1],{type:"image",mimeType:"image/jpeg",data:preview});
 assert.equal((await tool("show_version",{query:"Night"})).isError,true);assert.equal(facts(await tool("show_version",{query:"zzz"})).key,"zzz");
});
test("foreground round trip survives retried queueing, delivery, and completion",async()=>{
 const {tool,put,service,facts,preview}=fixture();
 await put("source","Source");
 const args={source_key:"source",stops:0.5,new_title:"Paler water"};
 const first=facts(await tool("lighten_foreground",args));
 const retry=facts(await tool("lighten_foreground",args));assert.deepEqual(retry,first);assert.equal(first.state,"queued");
 const next=()=>service("GET","/worker/next").then(r=>r.json());const item=(await next()).job;
 assert.deepEqual(item,{id:first.job_id,...args});
 assert.equal((await next()).job.id,item.id);
 const path="/worker/jobs/"+item.id+"/finish";
 const completion={ok:true,version_key:item.id};
 assert.equal((await service("POST",path,completion)).status,409);
 await put(item.id,item.new_title);assert.equal((await service("POST",path,completion)).status,200);
 assert.equal((await service("POST",path,completion)).status,200);
 const done=facts(await tool("edit_status",{job_id:item.id}));
 assert.deepEqual(done,{job_id:item.id,state:"completed",version_key:item.id});
 assert.deepEqual(facts(await tool("lighten_foreground",args)),done);
 assert.equal((await next()).job,null);
 assert.equal((await tool("show_version",{query:"Paler water"})).content[1].data,preview);
 assert.equal((await service("POST",path,{ok:false,error:"render failed"})).status,409);
});
test("unsafe keys, large requests, non-JPEG data, invalid stops, and workstation error details are rejected or redacted",async()=>{
 const {tool,put,api,service,facts,preview}=fixture();
 const uri="/worker/versions/sample";
 assert.equal((await service("PUT",uri,{title:"Test",photo:"../secret",preview})).status,400);
 assert.equal((await service("PUT",uri,{title:"Test",photo:"Test",preview:"AAAA"})).status,400);
 assert.equal((await service("PUT",uri,{title:"Test",photo:"Test",preview:"x".repeat(2*1024*1024)})).status,413);
 assert.equal((await api("GET","/worker/next",undefined,{authorization:"Bearer "+"x".repeat(32)})).status,401);
 await put("source","Source");
 for(const stops of ["1",-0.5,0,2.1])assert.equal((await tool("lighten_foreground",{source_key:"source",stops,new_title:"More"})).isError,true);
 const request=facts(await tool("lighten_foreground",{source_key:"source",stops:1,new_title:"More"}));
 await service("POST","/worker/jobs/"+request.job_id+"/finish",{ok:false,error:"a local directory name"});
 const outcome=facts(await tool("edit_status",{job_id:request.job_id}));
 assert.deepEqual(outcome,{job_id:request.job_id,state:"failed",error:"The workstation could not complete the edit."});
});

test("native calls queue independently, keep submission order and return upstream content",async()=>{
  const {tool,service,env,facts,put}=fixture();
  const one=facts(await tool("list_modules",{})).job_id;
  await new Promise(r=>setTimeout(r,2));
  const two=facts(await tool("get_history",{imgid:9})).job_id;
  const next=()=>service("GET","/worker/v2/next").then(r=>r.json()).then(x=>x.job);
  assert.deepEqual(await next(),{id:one,tool:"list_modules",arguments:{},native:true});
  const answer={ok:true,result:{content:[{type:"text",text:"upstream response"}]}};
  assert.equal((await service("POST","/worker/v2/jobs/"+one+"/finish",answer)).status,200);
  assert.equal((await service("POST","/worker/v2/jobs/"+one+"/finish",answer)).status,200);
  const result=await tool("preview_photo",{job_id:one});
  assert.deepEqual(result,answer.result);
  assert.equal((await next()).id,two);
  assert.equal((await service("POST","/worker/v2/jobs/"+one+"/finish",{ok:false,error:"changed"})).status,409);
  await service("POST","/worker/v2/jobs/"+two+"/finish",{ok:false,error:"Image unavailable."});
  assert.equal((await tool("edit_status",{job_id:two})).isError,true);
  assert.equal((await next()),null);
  await put("source","Source");
  const legacy=facts(await tool("lighten_foreground",{source_key:"source",stops:0.4,new_title:"Clouds"}));
  assert.equal((await next()).id,legacy.job_id);
  assert.ok(env.BUCKET.rows.size>0);
});

test("render and review return the latest preview without queuing delivery",async()=>{
  const {tool,service,facts,preview}=fixture();
  const input={path:"/work/photos/studio/scene.CR3"};
  const stack=[{operation:"exposure",params:{exposure:0.25},multi_priority:1,enabled:false}];
  const args={input,stack,width:0,height:720,history_end:-1};
  const submitted=facts(await tool("render",args));
  const next=()=>service("GET","/worker/v2/next").then(r=>r.json()).then(x=>x.job);
  const job=await next();
  assert.deepEqual(job,{id:submitted.job_id,tool:"render",arguments:args,native:true});
  const image={type:"image",mimeType:"image/jpeg",data:preview};
  const result={content:[image],isError:false};
  await service("POST","/worker/v2/jobs/"+job.id+"/finish",{ok:true,result});
  assert.deepEqual(await tool("preview_photo",{job_id:job.id}),result);
  assert.equal(await next(),null);
});

test("the native mask workflow preserves points, overlay, instance, and clean preview",async()=>{
  const {api,service,tool,facts,preview}=fixture();
  const read=()=>service("GET","/worker/v2/tools").then(r=>r.json());
  assert.equal((await api("GET","/worker/v2/tools")).status,401);
  assert.deepEqual(await read(),bootstrap);
  const initialize=async()=> (await (await api("POST","/mcp",{jsonrpc:"2.0",method:"initialize",id:3})).json()).result.instructions;
  assert.match(await initialize(),/ai_segment/);
  const names=["ai_segment","ai_refine_mask","list_masks","preview_mask","rename_mask","delete_mask","apply_mask"];
  for(const name of names) assert.ok(bootstrap.tools.some(t=>t.name===name));
  const points=[{x:0.4,y:0.2},{x:0.3,y:0.7,exclude:true}];
  for(const [name,args] of [
    ["ai_segment",{imgid:2,points,name:"Subject"}],
    ["apply_mask",{imgid:2,mask_id:7,operation:"exposure",multi_priority:1,params:{exposure:0.5},invert:false,opacity:85}],
  ]) {
    const {job_id}=facts(await tool(name,args));
    const {job}=await (await service("GET","/worker/v2/next")).json();
    assert.deepEqual(job,{id:job_id,tool:name,arguments:args,native:true});
    const result={content:[{type:"text",text:'{"imgid":2,"mask_id":7}'},
      {type:"image",mimeType:"image/jpeg",data:preview}],isError:false};
    assert.equal((await service("POST","/worker/v2/jobs/"+job_id+"/finish",{ok:true,result})).status,200);
    assert.deepEqual(await tool("preview_photo",{job_id}),result);
  }
  const stock={tools:bootstrap.tools.filter(t=>!names.includes(t.name))};
  await service("PUT","/worker/v2/tools",stock);
  assert.deepEqual(await read(),stock);
  assert.doesNotMatch(await initialize(),/ai_segment/);
});

test("native calls can return an inline response while the requesting chat waits",async()=>{
  const {env,service}=fixture(),live=createWorker(2500);
  const req=new Request("https://example.test/mcp",{method:"POST",headers:{"content-type":"application/json","oai-authenticated-user-id":"signed-in"},
    body:JSON.stringify({jsonrpc:"2.0",id:3,method:"tools/call",params:{name:"get_metadata",arguments:{imgid:1}}})});
  const pending=live.fetch(req,env);
  let job;
  for(let i=0;i<30 && !job;i++) {
    await new Promise(r=>setTimeout(r,4));
    job=(await(await service("GET","/worker/v2/next")).json()).job;
  }
  assert.ok(job);
  const native={content:[{type:"text",text:"camera metadata"}],structuredContent:{camera:"example"},_meta:{revision:1}};
  await service("POST","/worker/v2/jobs/"+job.id+"/finish",{ok:true,result:native});
  const result=(await(await pending).json()).result;
  assert.deepEqual(result,native);
});

test("Companion helpers require explicit image selection and trusted attachments",async()=>{
  const {tool,put,preview}=fixture();
  for(const [name,args] of [
    ["preview_photo",{version_key:"source",imgid:2}],["export_photo",{format:"jpeg"}],
    ["export_photo",{imgid:1,format:"tiff",include_location:"true"}],
    ["import_photo",{file:{file_name:"test.CR3",file_id:"file-1",download_url:"http://127.0.0.1/internal"}}],
    ["import_photo",{file:{file_name:"test.CR3",file_id:"file-1",download_url:"https://files.oaiusercontent.com.evil.test/example"}}],
  ])assert.equal((await tool(name,args)).isError,true,name);
  await put("source","Starting point");
  assert.equal((await tool("preview_photo",{version_key:"source"})).content[1].data,preview);
  assert.equal((await tool("preview_photo",{query:"Starting point"})).content[1].data,preview);
  assert.equal(JSON.parse((await tool("preview_photo",{})).content[0].text).versions[0].key,"source");
});

test("private multipart photo import downloads original bytes, cleans up after acknowledgment and refuses changed retries",async()=>{
  const {tool,env,service}=fixture();
  const origin="https://example.test",headers={origin,"oai-authenticated-user-id":"test-user"};
  const call=(method,path,body,extra={})=>worker.fetch(new Request(origin+path,{method,headers:{...headers,"content-type":"application/json",...extra},body}),env);
  assert.equal((await call("POST","/imports",JSON.stringify({filename:"test.CR3",size:5}),{"oai-authenticated-user-id":""})).status,401);
  assert.equal((await call("POST","/imports",JSON.stringify({filename:"test.CR3",size:5}),{origin:"https://other.invalid"})).status,403);
  const {upload_id}=await(await call("POST","/imports",JSON.stringify({filename:"test.CR3",size:5}))).json();
  const p="/imports/"+upload_id,bytes=new Uint8Array([1,2,3,4,5]);
  assert.equal((await call("POST",p+"/complete","{}")).status,409);
  assert.equal((await call("PUT",p+"/0",bytes)).status,200);
  assert.equal((await call("PUT",p+"/0",bytes)).status,200);
  assert.equal((await call("PUT",p+"/0",new Uint8Array([6,7,8,9,10]))).status,409);
  const status=await(await call("POST",p+"/complete",'{"title":"Photo"}')).json();
  const tracking=origin+"/imports/"+upload_id+"/status";
  assert.equal((await worker.fetch(new Request(tracking),env)).status,401);
  const poll=async()=> (await worker.fetch(new Request(tracking,{headers}),env)).json();
  assert.equal((await poll()).state,"queued");
  const job=(await(await service("GET","/worker/v2/next")).json()).job;
  assert.deepEqual(job,{id:status.job_id,tool:"import_photo",arguments:{upload_id,filename:"test.CR3",title:"Photo"}});
  const src=await service("GET","/worker/v2/uploads/"+upload_id);
  assert.equal(src.headers.get("X-Upload-Filename"),"test.CR3");
  assert.equal(src.headers.get("content-length"),"5");assert.deepEqual(new Uint8Array(await src.arrayBuffer()),bytes);
  assert.equal((await call("PUT",p+"/0",bytes)).status,409);
  await service("POST","/worker/v2/jobs/"+job.id+"/finish",{ok:true,content:[{type:"text",text:"imgid 1"}]});
  assert.equal((await service("GET","/worker/v2/uploads/"+upload_id)).status,404);
  assert.equal((await poll()).state,"completed");
  assert.equal((await tool("preview_photo",{job_id:job.id})).content[1].text,"imgid 1");
});

test("authenticated attachment import fetches only allowlisted ChatGPT uploads, strips the signed URL from stored jobs",async()=>{
  const {env,tool,service,facts}=fixture(),original=globalThis.fetch;
  try {
    const bytes=new Uint8Array([0,1,2,3,4,5]);
    globalThis.fetch=async (url,opts)=>{
      assert.deepEqual(opts,{redirect:"manual"});
      assert.equal(new URL(url).hostname,"files.oaiusercontent.com");
      return new Response(bytes,{headers:{"Content-Length":String(bytes.byteLength)}});
    };
    const job=facts(await tool("import_photo",{file:{file_id:"file-1",file_name:"studio.cr3",download_url:"https://files.oaiusercontent.com/example?opaque=secret-example"}}));
    assert.equal(job.state,"queued");
    const {job:ready}=await(await service("GET","/worker/v2/next")).json();
    assert.equal(ready.arguments.filename,"studio.cr3");
    const file=await service("GET","/worker/v2/uploads/"+ready.arguments.upload_id);
    assert.deepEqual(new Uint8Array(await file.arrayBuffer()),bytes);
    for(const row of env.BUCKET.rows.values())assert.ok(!String(row.value).includes("secret-example"));
  } finally {globalThis.fetch=original;}
});

test("a Drive CR3 reference and a plain attachment share one import and return the editable image",async t=>{
  const {tool,service,facts,preview}=fixture();
  const file={file_id:"file-drive-canon",file_name:"Studio.Cr3.BIN",mime_type:"application/octet-stream",download_url:"https://files.oaiusercontent.com/example?signature=test"};
  const bytes=Uint8Array.from([0,0,0,16,102,116,121,112,99,114,120,32,0,0,0,0]);
  const download=t.mock.method(globalThis,"fetch",async (url,options)=>{
    assert.equal(url,file.download_url);
    assert.deepEqual(options,{redirect:"manual"});
    return new Response(bytes,{headers:{"Content-Length":String(bytes.length)}});
  });
  const args={file,title:"Studio"};
  const queued=facts(await tool("upload_cr3",{drive_file:file,title:"Studio"}));
  assert.equal(queued.state,"queued");
  const plainArgs={...args,file:{...file,file_name:"Studio.Cr3"}};
  assert.equal(facts(await tool("import_photo",plainArgs)).job_id,queued.job_id);
  assert.equal(facts(await tool("upload_cr3",plainArgs)).job_id,queued.job_id);
  const {file_name,...unnamed}=file;
  assert.equal(facts(await tool("upload_cr3",{file:unnamed,filename:"Studio.Cr3",title:"Studio"})).job_id,queued.job_id);
  assert.equal(download.mock.callCount(),1);
  const {job}=await(await service("GET","/worker/v2/next")).json();
  assert.deepEqual(job,{id:queued.job_id,tool:"import_photo",arguments:{upload_id:queued.job_id,filename:"Studio.Cr3",title:"Studio"}});
  const transferred=await service("GET","/worker/v2/uploads/"+job.id);
  assert.equal(transferred.headers.get("X-Upload-Filename"),"Studio.Cr3");
  assert.deepEqual(new Uint8Array(await transferred.arrayBuffer()),bytes);
  const photo={version_key:job.id,imgid:42,filename:"Studio.Cr3",title:"Studio"};
  const content=[{type:"text",text:JSON.stringify(photo)},{type:"image",mimeType:"image/jpeg",data:preview}];
  assert.equal((await service("POST","/worker/v2/jobs/"+job.id+"/finish",{ok:true,content})).status,200);
  const ready=await tool("preview_photo",{job_id:job.id});
  assert.equal(facts(ready).state,"completed");
  assert.deepEqual(JSON.parse(ready.content[1].text),photo);
  assert.deepEqual(ready.content[2],content[1]);
  const retried=await tool("upload_cr3",args);
  assert.deepEqual(retried.content,ready.content);
  assert.equal(download.mock.callCount(),1);
});

test("an attachment redirect is rejected before following it or queuing an import",async t=>{
  const {tool,service}=fixture();
  const file={file_id:"redirected-cr3",file_name:"Studio.CR3",download_url:"https://files.oaiusercontent.com/original"};
  const download=t.mock.method(globalThis,"fetch",async (url,options)=>{
    assert.equal(url,file.download_url);
    assert.deepEqual(options,{redirect:"manual"});
    return Response.redirect("https://example.test/private",302);
  });
  const response=await tool("upload_cr3",{drive_file:file});
  assert.equal(response.isError,true);
  assert.match(response.content[0].text,/redirect/);
  assert.equal(download.mock.callCount(),1);
  assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);
});

test("upload_cr3 refuses missing files, other formats and ordinary Drive links before fetching",async t=>{
  const {tool,rpc,service}=fixture();
  const file={file_id:"file-drive",file_name:"Studio.CR3",download_url:"https://files.oaiusercontent.com/example"};
  const driveLink="https://drive.google.com/file/d/example/view";
  const download=t.mock.method(globalThis,"fetch",()=>{throw new Error("Unexpected attachment fetch");});
  assert.equal((await rpc("upload_cr3",{file},false)).status,401);
  for(const args of [
    {},{file:null},{file:driveLink},{file:{...file,download_url:driveLink}},
    {drive_file:file,file},{drive_file:driveLink},{drive_file:{...file,download_url:driveLink}},
    {file:{...file,file_name:"Studio.jpg"}},{file:{...file,file_name:"Studio.bin"}},
    {file:{...file,file_name:"Studio.CR3.bin.jpg"}},{file:{...file,file_name:"../Studio.CR3.bin"}},
    {file:{file_id:file.file_id,download_url:file.download_url}},
  ]) assert.equal((await tool("upload_cr3",args)).isError,true);
  assert.equal(download.mock.callCount(),0);
  assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);
});

test("missing input guides the chat to Drive and the manual picker requires an explicit choice",async()=>{
  const {tool,facts,service}=fixture();
  const waiting=facts(await tool("import_photo",{}));
  assert.equal(waiting.state,"awaiting_file");
  assert.equal(waiting.upload_url,undefined);
  assert.match(waiting.instructions,/drive_file/);
  const manual=facts(await tool("import_photo",{manual_upload:true}));
  assert.equal(manual.upload_url,"https://example.test/upload");
  assert.equal((await tool("import_photo",{manual_upload:"true"})).isError,true);
  assert.equal((await tool("import_photo",{manual_upload:true,upload_id:"existing"})).isError,true);
  assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);
});

test("native exports return the upstream result and separately resolve the latest delivery by path",async()=>{
  const {tool,env,facts,service}=fixture(),origin="https://example.test";
  const args={input:{imgid:7},out_path:"/output/x.jpg",format:"jpeg"};
  const result={
    content:[{type:"text",text:JSON.stringify({ok:true,paths:[args.out_path],exported:1,skipped:0})}],
    isError:false
  };
  const lookup=()=>tool("preview_photo",{export_path:args.out_path});
  assert.equal((await lookup()).isError,true);
  const deliveries=[];
  for(const version of [1,2]){
    if(version===2) await new Promise(resolve=>setTimeout(resolve,2));
    const {job_id}=facts(await tool("export_images",args));
    const {job}=await(await service("GET","/worker/v2/next")).json();
    assert.deepEqual(job,{id:job_id,tool:"export_images",arguments:args,native:true});
    const target="/worker/v2/exports/"+job_id+"/0";
    const upload=await worker.fetch(new Request(origin+target+"/0",{
      method:"PUT",headers:{authorization:"Bearer "+env.WORKSTATION_KEY},body:Uint8Array.from([1,2,version])
    }),env);
    assert.equal(upload.status,200);
    const {url}=await(await service("POST",target+"/complete",{filename:"x.jpg",mime_type:"image/jpeg",size:3,parts:1})).json();
    assert.equal(url,origin+"/downloads/"+job_id+"/0");
    const downloads=[{filename:"x.jpg",size:3,url,native_path:args.out_path}];
    const complete=()=>service("POST","/worker/v2/jobs/"+job_id+"/finish",{ok:true,result,downloads});
    if(version===2) {
      const put=env.BUCKET.put.bind(env.BUCKET);
      env.BUCKET.put=async(key,...rest)=>{
        if(key.startsWith("v2/delivery-index/")) throw new Error("Interrupted after committing the result");
        return put(key,...rest);
      };
      assert.equal((await complete()).status,500);
      env.BUCKET.put=put;
      assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);
    } else assert.equal((await complete()).status,200);
    const conflicting=[{...downloads[0],native_path:"/output/conflict.jpg"}];
    assert.equal((await service("POST","/worker/v2/jobs/"+job_id+"/finish",{ok:true,result,downloads:conflicting})).status,409);
    assert.equal((await env.BUCKET.list({prefix:"v2/delivery-index/",limit:5})).objects.length,version);
    deliveries.push({url,complete});
    assert.deepEqual(await tool("preview_photo",{job_id}),result);
    assert.equal(facts(await lookup()).downloads[0].url,url);
  }
  assert.notEqual(deliveries[0].url,deliveries[1].url);
  assert.equal((await deliveries[0].complete()).status,200);
  assert.equal(facts(await lookup()).downloads[0].url,deliveries[1].url);
});

test("private multi-part export provides an authenticated download and enforces exact size and file type",async()=>{
  const {tool,env,facts,service}=fixture(),origin="https://example.test";
  const {job_id}=facts(await tool("export_photo",{imgid:2,format:"tiff"}));
  const target="/worker/v2/exports/"+job_id+"/0";
  const upload=async(i,bytes)=>worker.fetch(new Request(origin+target+"/"+i,{method:"PUT",headers:{authorization:"Bearer "+env.WORKSTATION_KEY},body:Uint8Array.from(bytes)}),env);
  assert.equal((await upload(0,[1,2])).status,200);assert.equal((await upload(1,[3,4])).status,200);
  const args={filename:"export.tif",mime_type:"image/tiff",size:4,parts:2};
  assert.equal((await service("POST",target+"/complete",{...args,size:3})).status,409);
  assert.equal((await service("POST",target+"/complete",{...args,filename:"doc.html"})).status,400);
  const info=await(await service("POST",target+"/complete",args)).json();
  assert.equal(new URL(info.url).pathname,"/downloads/"+job_id+"/0");
  assert.equal((await worker.fetch(new Request(info.url),env)).status,401);
  const response=await worker.fetch(new Request(info.url,{headers:{"oai-authenticated-user-id":"owner"}}),env);
  assert.equal(response.headers.get("content-type"),"image/tiff");
  assert.ok(response.headers.get("content-disposition").startsWith("attachment;"));
  assert.deepEqual([...new Uint8Array(await response.arrayBuffer())],[1,2,3,4]);
});

test("retrying an explicit request ID does not reapply work, and the public preview tool returns a failed import",async()=>{
  const {tool,service,facts,env}=fixture();
  const id=crypto.randomUUID(),edit={imgid:2,request_id:id};
  const a=facts(await tool("reset_history",edit)), b=facts(await tool("reset_history",edit));
  assert.equal(a.job_id,id);assert.deepEqual(a,b);
  assert.equal((await tool("reset_history",{imgid:3,request_id:id})).isError,true);
  const native=(await(await service("GET","/worker/v2/next")).json()).job;
  assert.deepEqual(native.arguments,{imgid:2});
  await service("POST","/worker/v2/jobs/"+id+"/finish",{ok:true,content:[{type:"text",text:"history reset"}]});
  assert.equal(facts(await tool("reset_history",edit)).state,"completed");
  assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);

  const origin="https://example.test",headers={origin,"oai-authenticated-user-id":"owner","content-type":"application/json"};
  const send=(method,path,body)=>worker.fetch(new Request(origin+path,{method,headers,body}),env);
  const asset=await(await send("POST","/imports",JSON.stringify({filename:"invalid.CR3",size:1}))).json();
  await send("PUT","/imports/"+asset.upload_id+"/0",new Uint8Array([0]));
  const submitted=await(await send("POST","/imports/"+asset.upload_id+"/complete","{}")).json();
  await service("POST","/worker/v2/jobs/"+submitted.job_id+"/finish",{ok:false,error:"Unsupported camera file."});
  const result=await tool("preview_photo",{job_id:submitted.job_id});
  assert.equal(facts(result).state,"failed");assert.equal(result.isError,true);
  const browser=await(await send("GET","/imports/"+asset.upload_id+"/status")).json();
  assert.equal(browser.state,"failed");assert.equal(browser.error,"Unsupported camera file.");
});

import {organize} from "../client/library.js";

const identity = {"oai-authenticated-user-id":"test-owner"};
const sameOrigin = {...identity,origin:"https://example.test"};
async function galleryFixture() {
  const f=fixture();
  const entries=[
    {key:"first",imgid:41,group:41},
    {key:"second",imgid:44,group:41},
    {key:"third",imgid:76,group:76}
  ];
  for(const item of entries)await f.put(item.key,item.key);
  const sync=await f.service("PUT","/worker/v2/gallery",{photos:entries});
  assert.equal(sync.status,200);
  async function list(section){
    let cursor,rows=[];
    do {
      const result=await f.api("GET","/api/library/"+section+(cursor?"?cursor="+encodeURIComponent(cursor):""),undefined,identity);
      assert.equal(result.status,200);
      const body=await result.json();
      rows.push(...body.items);cursor=body.cursor;
    } while(cursor);
    return rows;
  }
  async function finish(job,outcome){
    return f.service("POST","/worker/v2/jobs/"+job+"/finish",outcome);
  }
  return {...f,entries,list,finish};
}

test("the library is private, paginated and groups by original rather than filename",async()=>{
  const {api,service,list,entries}=await galleryFixture();
  for(const path of ["photos","activity","saved/first","export/not-a-job/0","preview/private"])
    assert.equal((await api("GET","/api/library/"+path)).status,401);
  assert.equal((await api("PUT","/worker/v2/gallery",{photos:entries},identity)).status,401);
  assert.equal((await service("PUT","/worker/v2/gallery",{photos:[entries[0],entries[0]]})).status,400);
  const photos=await list("photos");
  const data=organize(photos,[]);
  assert.equal(photos.length,3);
  assert.equal(data.groups.length,2);
  assert.deepEqual(data.groups.map(g=>g.versions.length).sort(),[1,2]);
  const res=await api("GET","/api/library/saved/first",undefined,identity);
  assert.equal(res.headers.get("content-type"),"image/jpeg");
  assert.match(res.headers.get("cache-control"),/no-store/);
  assert.equal((await res.arrayBuffer()).byteLength,6);
  assert.equal((await api("GET","/api/library/saved/missing",undefined,identity)).status,404);
  assert.equal((await(await service("GET","/worker/v2/next")).json()).job,null);
});

test("clean previews survive replay, while errors, mask overlays and repeated identical frames stay out",async()=>{
  const {api,tool,list,finish,preview,facts}=await galleryFixture();
  const saved={ok:true,result:{isError:false,content:[{type:"image",mimeType:"image/jpeg",data:preview}]}};
  for(const [op,args] of [["render",{input:{path:"/work/photos/first/synthetic.jpg"}}],["apply_mask",{imgid:41}],["preview_mask",{imgid:41}]]){
    const id=facts(await tool(op,args)).job_id;
    assert.equal((await finish(id,saved)).status,200);
    assert.equal((await finish(id,saved)).status,200);
    const pic=await api("GET","/api/library/preview/"+id,undefined,identity);
    assert.equal(pic.status,op==="preview_mask"?404:200);
    if(pic.ok)assert.equal(Buffer.from(await pic.arrayBuffer()).toString("base64"),preview);
  }
  const fail=facts(await tool("render",{input:{imgid:41}})).job_id;
  await finish(fail,{ok:true,result:{...saved.result,isError:true}});
  const activity=await list("activity");
  assert.equal(activity.length,2);
  const data=organize(await list("photos"),activity);
  const group=data.groups.find(g=>g.id==="raw-41");
  assert.equal(group.frames.length,3);
  assert.equal(group.cover.kind,"preview");
});

test("refresh is same-origin, reuses a queued preview, and reports success or failure",async()=>{
  const {api,service,preview,finish}=await galleryFixture();
  const path="/api/library/refresh";
  assert.equal((await api("POST",path,{imgid:41},identity)).status,403);
  assert.equal((await api("POST",path,{imgid:410},sameOrigin)).status,404);
  const request=async imgid=>(await(await api("POST",path,{imgid},sameOrigin)).json()).id;
  const state=async id=>(await(await api("GET",path+"/"+id,undefined,identity)).json()).state;
  const id=await request(41);
  assert.equal(await request(41),id);
  const {job}=await(await service("GET","/worker/v2/next")).json();
  assert.deepEqual(job,{id,tool:"preview_photo",arguments:{imgid:41}});
  assert.equal(await state(id),"queued");
  await finish(id,{ok:true,content:[{type:"image",mimeType:"image/jpeg",data:preview}]});
  assert.equal(await state(id),"ready");
  const failed=await request(76);
  await finish(failed,{ok:false,error:"Missing image"});
  assert.equal(await state(failed),"failed");
});

test("backfill links helper and native exports by job input, keeps same-name deliveries distinct, and skips uncertain batch matches",async()=>{
  const {api,service,env,list}=await galleryFixture();
  const jobs=[
    ["export_photo",{version_key:"second"},1],
    ["export_photo",{imgid:76},1],
    ["export_images",{imgids:[41,76]},2],
    ["export_images",{input:{path:"/work/photos/first/renamed.jpg"}},1],
    ["export_images",{imgids:[41,76]},1],
  ];
  for(const [tool,args,count] of jobs){
    const id=crypto.randomUUID(), native=tool==="export_images";
    await env.BUCKET.put("v2/jobs/"+id,JSON.stringify({id,tool,arguments:args,native,created:Date.now()}));
    const downloads=[];
    for(let i=0;i<count;i++){
      const name="v2/exports/"+id+"/"+i;
      const info={filename:"Evening ©.jpg",mime_type:"image/jpeg",size:3,parts:1};
      await env.BUCKET.put(name+"/info",JSON.stringify(info));
      await env.BUCKET.put(name+"/parts/0",new Uint8Array([20,18,5]));
      downloads.push({...info,native_path:"/output/same.jpg"});
    }
    const outcome=native?{ok:true,result:{content:[]},downloads}:
      {ok:true,content:[{type:"text",text:JSON.stringify({downloads})}]};
    await env.BUCKET.put("v2/results/"+id,JSON.stringify(outcome));
  }
  for(let i=0;i<2;i++){
    let cursor=null;
    do {
      const res=await service("POST","/worker/v2/gallery/reindex",{cursor});
      assert.equal(res.status,200);
      cursor=(await res.json()).cursor;
    } while(cursor);
  }
  const {groups,unassigned}=organize(await list("photos"),await list("activity"));
  assert.equal(unassigned.length,1);
  const files=groups.find(g=>g.id==="raw-41").exports;
  assert.equal(files.length,3);
  assert.equal(groups.find(g=>g.id==="raw-76").exports.length,2);
  assert.equal(new Set(files.map(f=>f.download)).size,3);
  for(const file of files){
    assert.equal(file.name,"Evening ©.jpg");
    const download=await api("GET",file.download,undefined,identity);
    assert.match(download.headers.get("content-disposition"),/attachment/);
    const inline=await api("GET",file.url,undefined,identity);
    assert.equal(inline.headers.get("content-disposition"),null);
    assert.deepEqual([...new Uint8Array(await inline.arrayBuffer())],[20,18,5]);
  }
});
