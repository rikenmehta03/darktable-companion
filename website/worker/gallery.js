// Companion owns the saved preview and job data. Keep the gallery index small
// and refer to those bytes so browsing cannot develop or export a photo.
const galleryCatalogKey = "gallery/v1/catalog";
const activityPrefix = "gallery/v1/activity/";
const previewTools = new Set(["render", "preview_photo", "apply_mask"]);
const exportTools = new Set(["export_photo", "export_images"]);
const webImages = new Set(["image/png", "image/jpeg", "image/webp", "image/avif"]);
const isImage = n => Number.isSafeInteger(n) && n > 0 && n <= 2147483647;
const activityKey = (id, i = 0) => activityPrefix + id + "/" + i;

function source(args) {
  if (isImage(args.imgid)) return args.imgid;
  if (isImage(args.input?.imgid)) return args.input.imgid;
  if (typeof args.version_key === "string") return args.version_key;
  const path = args.input?.path;
  if (typeof path !== "string") return null;
  return /^(?:\/work\/photos\/)?([a-z0-9][a-z0-9-]{0,95})(?:\/[^/]+)?$/.exec(path)?.[1] ?? null;
}
function cleanImage(outcome) {
  const result = outcome?.result ?? outcome;
  if (!outcome?.ok || result?.isError) return;
  return result?.content?.find(c => c.type === "image" && webImages.has(c.mimeType) && c.data);
}
function row(object) {
  return JSON.parse(decodeURIComponent(object.customMetadata.item));
}
function save(bucket, event) {
  return bucket.put(activityKey(event.id, event.index), "", {
    onlyIf: {etagDoesNotMatch:"*"},
    customMetadata: {item: encodeURIComponent(JSON.stringify(event))}
  });
}

export function createGallery({expect, json, bodyJSON, fields, owner, browserWrite, getJson,
  jobId, versionKey, versionPath, jobKey, resultKey, exportKey, exportPart, fileResponse,
  digest, hex, summary, queueNative, requestId}) {
  async function record(bucket, job, outcome) {
    const {id, arguments: args, tool, created: at} = job;
    if (!outcome?.ok || outcome.result?.isError) return;
    const ref = source(args);
    if (previewTools.has(tool)) {
      // The immutable version JPEG already appears in the gallery. Never
      // substitute a temporary mask overlay for a clean development preview.
      if (!ref || (tool === "preview_photo" && args.version_key)) return;
      const image = cleanImage(outcome);
      if (!image) return;
      const hash = hex(await digest(new TextEncoder().encode(image.data)));
      const variant = args.history_end >= 0 || !!args.disable_tone_mappers;
      await save(bucket, {kind:"preview", ref, at, id, hash, variant});
    } else if (exportTools.has(tool)) {
      // darktable returns written paths in input order, omitting skips.
      // Never guess the identity of a skipped file by its output name.
      const ids = Array.isArray(args.imgids) && args.imgids.length ? args.imgids : [ref];
      const count = outcome.downloads?.length ?? (() => {
        const content = outcome.result?.content ?? outcome.content ?? [];
        for (const c of content) {
          if (c.type !== "text") continue;
          try {
            const reply = JSON.parse(c.text);
            if (Array.isArray(reply.downloads)) return reply.downloads.length;
            if (Array.isArray(reply.paths)) return reply.paths.length;
          } catch { /* Native results can include plain text. */ }
        }
        return 1;
      })();
      for (let index = 0; index < Math.min(count, 16); index++) {
        const info = await getJson(bucket, exportKey(id, index));
        if (!info) continue;
        await save(bucket, {kind:"export", ref:ids.length === count ? ids[index] : null,
          at, id, index, name:info.filename, bytes:info.size, viewable:webImages.has(info.mime_type)});
      }
    }
  }

  async function page(request, bucket, kind) {
    const cursor = new URL(request.url).searchParams.get("cursor");
    const photos = kind === "photos";
    const list = await bucket.list({prefix:photos ? "versions/" : activityPrefix,
      include:["customMetadata"], limit:250, ...(cursor ? {cursor} : {})});
    const catalog = photos ? await getJson(bucket, galleryCatalogKey) : null;
    const byKey = new Map(catalog?.photos.map(item => [item.key,item]));
    const items = list.objects.map(o => {
      if (!photos) return row(o);
      const info = summary(o);
      return {...info, ...byKey.get(info.key), at:o.uploaded?.getTime() ?? 0};
    });
    return {items, cursor:list.truncated ? list.cursor : null};
  }

  async function worker(request, bucket, path, method) {
    if (path === "/worker/v2/gallery" && method === "PUT") {
      const data = await bodyJSON(request, 4 * 1024 * 1024);
      fields(data, ["photos"]);
      expect(Array.isArray(data.photos), "Expected the catalog photo list.");
      const keys = new Set(), ids = new Set();
      for (const item of data.photos) {
        fields(item, ["key", "imgid", "group"]);
        versionKey(item.key);
        expect(isImage(item.imgid) && isImage(item.group) && !ids.has(item.imgid) && !keys.has(item.key),
          "Invalid or duplicate catalog entry.");
        keys.add(item.key);
        ids.add(item.imgid);
      }
      expect(data.photos.every(p => ids.has(p.group)), "Unknown original.");
      await bucket.put(galleryCatalogKey, JSON.stringify(data));
      return json({ok:true, count:keys.size});
    }
    if (path === "/worker/v2/gallery/reindex" && method === "POST") {
      // Bounded, restartable migration of jobs saved before gallery support.
      const {cursor} = await bodyJSON(request, 8192);
      const jobs = await bucket.list({prefix:"v2/jobs/",limit:6,...(cursor ? {cursor} : {})});
      for (const obj of jobs.objects) {
        const job = await getJson(bucket, obj.key);
        if (job && (previewTools.has(job.tool) || exportTools.has(job.tool)))
          await record(bucket, job, await getJson(bucket, resultKey(job.id)));
      }
      return json({count:jobs.objects.length, cursor:jobs.truncated ? jobs.cursor : null});
    }
    if (path === "/worker/v2/gallery/check" && method === "GET") {
      // Verify counts through the real index without returning any photo data.
      const [photos, activity] = await Promise.all(["photos","activity"].map(k=>page(request,bucket,k)));
      const mapped = photos.items.filter(p=>p.imgid);
      const refs = new Set(mapped.flatMap(p=>[p.key,p.imgid]));
      const files = activity.items.filter(e=>e.kind==="export");
      return json({photos:photos.items.length, mapped:mapped.length, originals:new Set(mapped.map(p=>p.group)).size,
        previews:activity.items.length-files.length, exports:files.length,
        unmatched:files.filter(e=>!refs.has(e.ref)).length, more:!!(photos.cursor||activity.cursor)});
    }
    return json({error:"Not found."},404);
  }

  async function browser(request, bucket, path, method) {
    owner(request);
    const list = /^\/api\/library\/(photos|activity)$/.exec(path);
    if (list && method === "GET") return json(await page(request, bucket, list[1]));
    const headers = {"cache-control":"private, no-store","x-content-type-options":"nosniff",
      "cross-origin-resource-policy":"same-origin"};
    const saved = /^\/api\/library\/saved\/([^/]+)$/.exec(path);
    if (saved && method === "GET") {
      const obj = await bucket.get(versionPath(versionKey(saved[1])));
      expect(obj, "Saved preview unavailable.",404);
      return new Response(obj.body ?? await obj.arrayBuffer(), {headers:{...headers,"content-type":"image/jpeg"}});
    }
    const preview = /^\/api\/library\/preview\/([^/]+)$/.exec(path);
    if (preview && method === "GET") {
      const id = jobId(preview[1]);
      const entry = await bucket.head(activityKey(id));
      expect(entry && row(entry).kind === "preview", "Preview unavailable.",404);
      const image = cleanImage(await getJson(bucket, resultKey(id)));
      expect(image, "Preview unavailable.",404);
      const raw = atob(image.data);
      const bytes = new Uint8Array(raw.length);
      for (let i=0;i<bytes.length;i++) bytes[i]=raw.charCodeAt(i);
      return new Response(bytes,{headers:{...headers,"content-type":image.mimeType}});
    }
    const file = /^\/api\/library\/export\/([^/]+)\/(\d+)$/.exec(path);
    if (file && method === "GET") {
      const id = jobId(file[1]), index = Number(file[2]);
      const info = index < 16 && await getJson(bucket, exportKey(id,index));
      expect(info && webImages.has(info.mime_type), "Download this file to view it.",404);
      const response = fileResponse(bucket, i=>exportPart(id,index,i), info, false);
      response.headers.set("cross-origin-resource-policy","same-origin");
      return response;
    }
    if (path === "/api/library/refresh" && method === "POST") {
      browserWrite(request);
      const args = await bodyJSON(request,1024);
      fields(args, ["imgid"]);
      const catalog = await getJson(bucket,galleryCatalogKey);
      const photo = catalog?.photos.find(p=>p.imgid===args.imgid);
      expect(photo && await bucket.head(versionPath(photo.key)), "Choose a published image.",404);
      const id = await requestId("gallery-preview",args.imgid,Math.floor(Date.now()/15000));
      await queueNative(bucket,"preview_photo",args,id);
      return json({id},202);
    }
    const refresh = /^\/api\/library\/refresh\/([^/]+)$/.exec(path);
    if (refresh && method === "GET") {
      const id = jobId(refresh[1]);
      const job = await getJson(bucket,jobKey(id));
      expect(job?.tool === "preview_photo" && job.arguments.imgid, "Unknown preview.",404);
      if (await bucket.head(activityKey(id))) return json({state:"ready"});
      const result = await getJson(bucket,resultKey(id));
      if (result && !cleanImage(result)) return json({state:"failed"});
      return json({state:"queued"});
    }
    return json({error:"Not found."},404);
  }
  return {worker, browser, record};
}
