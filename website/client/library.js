export const byDate = (a,b) => b.at - a.at || String(b.id).localeCompare(String(a.id));

export function organize(photos, activity) {
  const groups = new Map(), versions = new Map(), unassigned = [];
  for (const v of photos) {
    const id = v.group ? "raw-" + v.group : "saved-" + v.key;
    if (!groups.has(id)) groups.set(id, {id, versions:[], frames:[], exports:[], at:0});
    const group = groups.get(id);
    group.versions.push(v);
    versions.set(v.key,{group,v});
    if (v.imgid) versions.set(v.imgid,{group,v});
    group.frames.push({kind:"saved",id:v.key,at:v.at,version:v,
      url:"/api/library/saved/" + encodeURIComponent(v.key)});
  }
  const seen = new Set();
  for (const item of [...activity].sort(byDate)) {
    const entry = versions.get(item.ref);
    if (item.kind === "export") {
      const suffix = item.id + "/" + item.index;
      const file = {...item, uid:suffix, version:entry?.v, download:"/downloads/" + suffix,
        url:item.viewable ? "/api/library/export/" + suffix : null};
      (entry?.group.exports ?? unassigned).push(file);
    } else if (entry) {
      // Reopening the very same rendered bytes doesn't create a new edit.
      const key = entry.v.key + "/" + item.hash + "/" + item.variant;
      if (seen.has(key)) continue;
      seen.add(key);
      entry.group.frames.push({...item,version:entry.v,url:"/api/library/preview/" + item.id});
    }
  }
  for (const g of groups.values()) {
    g.versions.sort((a,b)=>a.at-b.at || (a.imgid??0)-(b.imgid??0));
    g.frames.sort(byDate);
    g.cover = g.frames.find(f=>!f.variant) ?? g.frames[0];
    g.name = g.versions[0].photo;
    g.at = Math.max(g.cover.at,g.exports[0]?.at ?? 0);
    g.search = [...g.versions.flatMap(v=>[v.photo,v.title,v.imgid && "#"+v.imgid]),
      ...g.exports.map(f=>f.name)].filter(Boolean).join(" ").toLocaleLowerCase();
  }
  return {groups:[...groups.values()].sort(byDate),unassigned};
}

export async function api(url, options) {
  const res = await fetch(url,options);
  if (!res.ok || !res.headers.get("content-type")?.includes("application/json")) {
    if (res.status===401 || res.redirected) throw Error("Sign in again to open your library.");
    throw Error("Couldn’t reach the library. Check your connection and try again.");
  }
  return res.json();
}

async function pages(section,signal) {
  const items=[];
  let cursor;
  do {
    const next=await api("/api/library/"+section+(cursor?"?cursor="+encodeURIComponent(cursor):""),{signal});
    items.push(...next.items);
    if (cursor && cursor===next.cursor) throw Error("Couldn’t load the next page of photos.");
    cursor=next.cursor;
  } while(cursor);
  return items;
}

export async function loadLibrary({signal}) {
  const [photos,activity] = await Promise.all([pages("photos",signal),pages("activity",signal)]);
  return organize(photos,activity);
}
