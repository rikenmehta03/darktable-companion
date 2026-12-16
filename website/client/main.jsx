import {useEffect, useRef, useState} from "react";
import {createRoot} from "react-dom/client";
import {MantineProvider, Modal, Loader} from "@mantine/core";
import {QueryClient, QueryClientProvider, useQuery} from "@tanstack/react-query";
import {Aperture, ArrowDownWideNarrow, BookOpen, Check, ChevronDown, ChevronLeft, ChevronRight, CircleAlert,
  CloudDownload, Download, FileImage, Grid2X2, Grid3X3, SquareSplitHorizontal, Images, RefreshCw, Search, Upload, X} from "lucide-react";
import {Photo,frameTitle} from "./preview.jsx";
import {Comparison} from "./comparison.jsx";
import {api,loadLibrary} from "./library.js";
import "@mantine/core/styles.css";
import "./styles.css";
import "./comparison.css";

const client = new QueryClient();
const plural = (n,noun) => n+" "+noun+(n===1?"":"s");
const date = t => t ? new Date(t).toLocaleString(undefined,{month:"short",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit"}) : "";
const size = n => n>=1048576 ? (n/1048576).toFixed(1)+" MB" : Math.max(1,Math.round(n/1024))+" KB";
const ext = name => name.includes(".") ? name.split(".").pop().toUpperCase() : "";
function Header() {
  const [help,setHelp]=useState(false);
  return <>
    <header className="top"><nav className="wrap">
      <a className="brand" href="/"><Aperture size={29} strokeWidth={1.6}/><span>Darkroom <span>Companion</span></span></a>
      <div className="actions">
        <button className="soft guide" onClick={()=>setHelp(true)} aria-label="Workflow guide"><BookOpen size={18}/><span>Workflow</span></button>
        <a className="primary" href="/upload"><Upload size={17}/>Import<span className="wide"> photo</span></a>
      </div>
    </nav></header>
    <Modal opened={help} onClose={()=>setHelp(false)} title="Editing with ChatGPT" centered padding="xl" radius="md">
      <div className="help">
        <p>Choose Darkroom Companion in ChatGPT and ask to open a photo by filename. For a specific edit, use the image number shown in its preview.</p>
        <p>To import from Google Drive, add Darkroom Workflow in ChatGPT under Plugins → Add ZIP file. Select it in a new chat and ask for the RAW by name.</p>
        <a className="primary" href="/darkroom-companion.zip"><Download size={16}/>Download Darkroom Workflow</a>
        <p>Saved previews and exports stay available here while your workstation is offline. New previews require the workstation to be online.</p>
        <a className="link" href="/status">Service status</a>
      </div>
    </Modal>
  </>;
}

function Card({group:g,open}) {
  const n=g.exports.length;
  return <article className="card">
    <button className="cover" onClick={()=>open("previews")} aria-label={"View previews of "+g.name}>
      <Photo src={g.cover.url} key={g.cover.url} alt={g.name}/>
    </button>
    <div className="caption">
      <button onClick={()=>open("previews")} className="details" title={g.name}>
        <strong>{g.name}</strong>
        <span>{plural(g.frames.length,"preview")}{g.versions.length>1 && " · "+plural(g.versions.length,"edit")}</span>
      </button>
      {n>0 ? <button className="export-count" onClick={()=>open("exports")} aria-label={plural(n,"export")+" for "+g.name}>
        <Download size={15}/>{plural(n,"export")}</button> : <span className="none">No exports</span>}
    </div>
  </article>;
}

function FileRow({file,selected,onView,showEdit}) {
  const description=<>
    <span className="format">{ext(file.name)||"FILE"}</span>
    <span className="row-text"><strong title={file.name}>{file.name}</strong><small>{size(file.bytes)}{showEdit && file.version?.imgid ? " · #"+file.version.imgid : ""}</small><small>{date(file.at)}</small></span>
  </>;
  return <div className={"file-row"+(selected?" selected":"")}>
    {file.url && onView ? <button className="file-info" onClick={onView} aria-label={"View export "+file.name}>{description}</button> :
      <div className="file-info">{description}</div>}
    <a className="icon download" aria-label={"Download "+file.name} title={"Download "+file.name} href={file.download} download={file.name}><Download size={18}/></a>
  </div>;
}

function UpdatePreview({id,onReady}) {
  const [job,setJob]=useState(null);
  const [state,setState]=useState("");
  async function start(){
    setState("queued");
    try {
      const result=await api("/api/library/refresh",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({imgid:id})});
      setJob(result.id);
    } catch {setState("failed");}
  }
  useEffect(()=>{
    if(!job)return;
    let stopped=false, timer, attempts=0;
    async function poll(){
      try {
        const r=await api("/api/library/refresh/"+job);
        if(stopped)return;
        if(r.state==="ready") {
          await onReady(job);
          if(!stopped)setState("ready");
        } else if(r.state==="failed") setState("failed");
        else if(++attempts>=25) setState("waiting");
        else {timer=setTimeout(poll,2200);return;}
      } catch {if(!stopped)setState("failed");}
      if(!stopped)setJob(null);
    }
    timer=setTimeout(poll,700);
    return ()=>{stopped=true;clearTimeout(timer);};
  },[job]);
  return <div className="refresh-box">
    <button className="soft" disabled={state==="queued"} onClick={start}>
      {state==="ready"?<Check size={15}/>:<RefreshCw size={15} className={state==="queued"?"spin":""}/>}
      {state==="queued"?"Waiting for darktable…":"Refresh from darktable"}</button>
    <span role="status">{state==="failed"?"Preview failed. Check your workstation and retry.":state==="waiting"?"Still queued. Reload the library when your workstation is online.":state==="ready"?"Preview updated.":""}</span>
  </div>;
}

function Viewer({groups,library,selected,setSelected,reload}) {
  const [comparison,setComparison]=useState(null);
  const dialog=useRef();
  const index=groups.findIndex(g=>g.id===selected.group);
  const group=groups[index];
  const tab=selected.tab;
  const shown=group && [...group.frames,...group.exports].find(f=>f.url===selected.url) || group?.cover;
  const setView=(tab,url)=>setSelected({group:group.id,tab,url});
  const move=delta=>{
    const next=groups[index+delta];
    if(next)setSelected({group:next.id,tab:"previews",url:next.cover.url});
  };
  useEffect(()=>{
    const el=dialog.current;
    if(!el)return;
    el.showModal();
    const original=document.body.style.overflow;
    document.body.style.overflow="hidden";
    return ()=>{el.close();document.body.style.overflow=original;};
  },[]);
  useEffect(()=>{if(!group)setSelected(null);},[group]);
  useEffect(()=>{
    // Refresh disables its button while queued, which can move focus to body.
    function navigate(event) {
      if(comparison || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      if(event.key==="ArrowLeft")move(-1);
      if(event.key==="ArrowRight")move(1);
    }
    window.addEventListener("keydown",navigate);
    return ()=>window.removeEventListener("keydown",navigate);
  });
  if(!group)return null;
  const file=shown.kind==="export";
  const imgid=shown.version?.imgid;
  const panel=tab==="exports";
  return <dialog className="viewer" ref={dialog} aria-label={"Photo viewer for "+group.name} onCancel={()=>setSelected(null)}>
    <div className="viewer-top">
      <div className="v-name"><Aperture size={23}/><strong>{group.name}</strong></div>
      <div className="actions">
        <button className="icon" disabled={index===0} aria-label="Previous photo" onClick={()=>move(-1)}><ChevronLeft/></button>
        <span>{index+1} / {groups.length}</span>
        <button className="icon" disabled={index===groups.length-1} aria-label="Next photo" onClick={()=>move(1)}><ChevronRight/></button>
        <button className="icon close" aria-label="Close viewer" onClick={()=>setSelected(null)}><X/></button>
      </div>
    </div>
    <div className="viewer-body">
      <div className="stage">
        <div className="canvas"><Photo key={shown.url} src={shown.url} alt={file?shown.name:group.name} eager/></div>
        <div className="legend"><span>{file?"Export · ":""}{frameTitle(shown,group)}{imgid?" · #"+imgid:""}</span>
          {file?<a className="link" href={shown.download} download={shown.name}>Download</a>:<span>{date(shown.at)}</span>}
        </div>
      </div>
      <aside>
        <div className="tabs preview-tabs">
          <button aria-pressed={!panel} onClick={()=>setView("previews",file?group.cover.url:shown.url)}>Previews <span>{group.frames.length}</span></button>
          <button aria-pressed={panel} onClick={()=>setView("exports",file?shown.url:group.exports.find(f=>f.url)?.url||shown.url)}>Exports <span>{group.exports.length}</span></button>
          {!panel && (group.frames.length>1 || library.length>1) &&
            <button className="compare-open" onClick={()=>setComparison({frame:shown,group,library})}>
              <SquareSplitHorizontal size={16}/>Compare
            </button>}
        </div>
        <div className="history" key={group.id+tab}>
          {panel ? <>
            {!group.exports.length && <div className="empty-mini"><FileImage/><p>No exports for this photo yet.</p></div>}
            {group.exports.length>0 && !file && <p className="hint">Showing the photo preview. Download a file below to open it in its original format.</p>}
            {group.exports.map(f=><FileRow key={f.uid} file={f} showEdit={group.versions.length>1} selected={f.url===shown.url} onView={()=>setView("exports",f.url)}/>)}
          </> : group.frames.map(f=><button key={f.url} aria-pressed={shown.url===f.url} className="frame-row" onClick={()=>setView("previews",f.url)}>
            <span className="mini"><Photo src={f.url}/></span>
            <span className="row-text"><strong>{frameTitle(f,group)}</strong><small>{date(f.at)}</small>
            {group.versions.length>1 && <small>{f.version.imgid?"#"+f.version.imgid+" · ":""}{f.version.title}</small>}</span>
            {f.url===shown.url && <Check size={16}/>}
          </button>)}
        </div>
        {!panel && imgid && <UpdatePreview key={imgid} id={imgid} onReady={async job=>{
          const refreshed=await reload({throwOnError:true});
          const frame=refreshed.data.groups.find(g=>g.id===group.id)?.frames.find(f=>f.id===job);
          if(frame)setSelected(current=>current?.group===group.id && current.url===selected.url?{...current,url:frame.url}:current);
        }}/>}
      </aside>
    </div>
    {comparison && <Comparison initial={comparison} onDone={()=>setComparison(null)}/>}
  </dialog>;
}

function Library() {
  const query=useQuery({queryKey:["library"],queryFn:loadLibrary,staleTime:15000,retry:1,refetchOnWindowFocus:true});
  const [search,setSearch]=useState("");
  const [filter,setFilter]=useState("all");
  const [sort,setSort]=useState("recent");
  const [dense,setDense]=useState(false);
  const [selected,setSelected]=useState(null);
  const [other,setOther]=useState(false);
  const {groups=[],unassigned=[]}=query.data??{};
  const withFiles=groups.filter(g=>g.exports.length);
  const total=groups.reduce((n,g)=>n+g.exports.length,0)+unassigned.length;
  const visible=groups.filter(g=>(filter==="all"||(filter==="yes")===!!g.exports.length) && g.search.includes(search.trim().toLocaleLowerCase()));
  if(sort==="name")visible.sort((a,b)=>a.name.localeCompare(b.name,undefined,{numeric:true}));
  if(sort==="oldest")visible.reverse();
  const filters=[["all","All photos",groups.length],["yes","With exports",withFiles.length],["no","No exports",groups.length-withFiles.length]];
  return <><Header/>
    <main className="wrap">
      <div className="intro">
        <div><h1>Photo library</h1>
          <p className="summary">{query.data ? plural(groups.length,"original")+" · "+plural(total,"export") : query.isPending?"Loading your photos…":"Library unavailable"}</p>
        </div>
        <div className="tools">
          <label className="search"><Search size={18}/><input aria-label="Search photos and exports" placeholder="Search photos and exports" value={search} onChange={e=>setSearch(e.target.value)}/>
            {search && <button className="icon" aria-label="Clear search" onClick={()=>setSearch("")}><X size={16}/></button>}</label>
          <button className="icon reload" aria-label="Reload library" title="Reload library" disabled={query.isFetching} onClick={()=>query.refetch()}><RefreshCw size={17} className={query.isFetching?"spin":""}/></button>
        </div>
      </div>
      {!!groups.length && <div className="toolbar">
        <div className="tabs filters">{filters.map(([key,label,n])=><button key={key} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{label} <span>{n}</span></button>)}</div>
        <div className="display">
          <label className="sort"><ArrowDownWideNarrow size={17}/><select aria-label="Sort photos" value={sort} onChange={e=>setSort(e.target.value)}>
            <option value="recent">Recently updated</option><option value="oldest">Oldest first</option><option value="name">Filename</option>
          </select><ChevronDown size={15}/></label>
          <div className="density"><button className="icon" title="Large grid" aria-label="Large grid" aria-pressed={!dense} onClick={()=>setDense(false)}><Grid2X2 size={16}/></button>
          <button className="icon" title="Compact grid" aria-label="Compact grid" aria-pressed={dense} onClick={()=>setDense(true)}><Grid3X3 size={16}/></button></div>
        </div>
      </div>}
      {query.isError && <div className="issue" role="alert"><CircleAlert size={19}/>{query.error.message}<button className="link" onClick={()=>query.refetch()}>Retry</button></div>}
      {query.isPending && <div className="center"><Loader color="#bbdacb" size="sm"/></div>}
      {!!visible.length && <div className={"grid"+(dense?" dense":"")}>{visible.map(g=>
        <Card key={g.id} group={g} open={tab=>setSelected({group:g.id,tab,url:tab==="exports"?(g.exports.find(f=>f.url)?.url||g.cover.url):g.cover.url})}/>)}</div>}
      {query.data && !visible.length && <div className="center">
        <Images size={35}/><h2>{groups.length?"No photos match":"Your library is empty"}</h2>
        {groups.length ? <button className="link" onClick={()=>{setSearch("");setFilter("all");}}>Clear search and filters</button>:
          <a href="/upload" className="primary"><Upload size={16}/>Import your first photo</a>}</div>}
      {!!unassigned.length && <button className="misc link" onClick={()=>setOther(true)}><CloudDownload size={16}/>Other exports ({unassigned.length})</button>}
    </main>
    {selected && <Viewer groups={visible} library={groups} selected={selected} setSelected={setSelected} reload={query.refetch}/>}
    <Modal opened={other} onClose={()=>setOther(false)} title="Other exports" centered><p className="hint">These files have no confirmed original in this library.</p>
      {unassigned.map(f=><FileRow key={f.uid} file={f}/>)}</Modal>
  </>;
}

createRoot(document.querySelector("#library")).render(
  <MantineProvider forceColorScheme="dark"><QueryClientProvider client={client}><Library/></QueryClientProvider></MantineProvider>
);
