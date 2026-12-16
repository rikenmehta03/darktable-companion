import {useLayoutEffect, useRef, useState} from "react";
import {Check, ChevronDown, ChevronsLeftRight, Columns2, ImageOff, Repeat2, SquareSplitHorizontal, X} from "lucide-react";
import {Photo, frameTitle} from "./preview.jsx";

const letter = side => side === 0 ? "A" : "B";
const timestamp = at => at ? new Date(at).toLocaleString(undefined, {
  month:"short", day:"numeric", hour:"numeric", minute:"2-digit", second:"2-digit"
}) : "";

function Overlay({label, className, close, children}) {
  const ref = useRef();
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} className={className} aria-label={label} onCancel={event => {
    // Escape closes only the top dialog. Keep the underlying viewer in place.
    event.preventDefault();
    event.stopPropagation();
    close();
  }}>{children}</dialog>;
}

function Caption({item, filenames=false}) {
  const {group,frame} = item;
  const title = frameTitle(frame,group);
  const details = [filenames && title, frame.version.imgid && "#"+frame.version.imgid, timestamp(frame.at)].filter(Boolean).join(" · ");
  return <span className="row-text">
    <strong>{filenames ? group.name : title}</strong>
    <small title={details}>{details}</small>
  </span>;
}

function Picker({library, pair, side, select, cancel}) {
  const other = pair[1-side];
  const [groupId,setGroupId] = useState((pair[side] ?? other).group.id);
  const group = library.find(g=>g.id===groupId);
  const caption = "Choose preview "+letter(side);
  return <Overlay className="pair-picker" label={caption} close={cancel}>
    <header>
      <h2>{caption}</h2>
      <button className="icon" aria-label="Cancel selection" onClick={cancel}><X size={20}/></button>
    </header>
    <div className="picker-context">
      <div className="pair-reference">
        <span className="pair-letter">{letter(1-side)}</span>
        <span className="mini"><Photo src={other.frame.url}/></span>
        <Caption item={other} filenames={group.id!==other.group.id}/>
      </div>
      <label className="original-select">
        <select value={groupId} aria-label="Original photo" onChange={e=>setGroupId(e.target.value)}>
          {library.map(g=><option key={g.id} value={g.id}>
            {g.name}{g.versions[0].imgid ? " · #"+g.versions[0].imgid : ""}
          </option>)}
        </select>
        <ChevronDown size={16}/>
      </label>
    </div>
    <div className="picker-grid" key={groupId}>
      {group.frames.map(frame=>{
        const locked = frame.url===other.frame.url;
        const active = frame.url===pair[side]?.frame.url;
        return <button key={frame.url} className="candidate" disabled={locked} aria-pressed={active}
          onClick={()=>select({frame,group})}>
          <span className="candidate-image">
            <Photo src={frame.url} alt=""/>
            {(locked||active) && <span className="pair-letter">{letter(locked ? 1-side : side)}</span>}
          </span>
          <Caption item={{group,frame}}/>
        </button>;
      })}
    </div>
    {group.frames.length===1 && group.id===other.group.id &&
      <p className="picker-note">This original has one preview. Choose another photo above.</p>}
  </Overlay>;
}

function Divider({position,onMove}) {
  // A real range provides keyboard controls. The entire photo is the drag target.
  function move(e) {
    const rect=e.currentTarget.getBoundingClientRect();
    const percent=100*(e.clientX-rect.left)/rect.width;
    onMove(Math.min(100,Math.max(0,Math.round(percent))));
  }
  return <>
    <input type="range" className="divider-range" min={0} max={100} step={1} value={position}
      aria-label="Comparison divider" aria-valuetext={position+"% preview A, "+(100-position)+"% preview B"}
      onChange={e=>onMove(e.target.valueAsNumber)}
      onPointerDown={e=>{
        if (!e.isPrimary || e.button!==0) return;
        e.preventDefault();
        e.currentTarget.focus({preventScroll:true});
        e.currentTarget.setPointerCapture(e.pointerId);
        move(e);
      }}
      onPointerMove={e=>{if(e.isPrimary && e.currentTarget.hasPointerCapture(e.pointerId))move(e);}}
      onDoubleClick={()=>onMove(50)}/>
    <span className="split-line" aria-hidden="true"><span><ChevronsLeftRight size={22}/></span></span>
  </>;
}

function Images({pair,mode,position,setPosition}) {
  const [sizes,setSizes] = useState({});
  const [retry,setRetry] = useState(0);
  const ratios = pair.map(p=>sizes[p.frame.url]);
  const ready = ratios.every(Boolean);
  const failure = ratios.findIndex(n=>n===0);
  const slider = mode==="slider";
  // Fit both previews within the same centered viewport. Never distort one
  // to match a different crop. Only the clipping edge moves during a wipe.
  const ratio = ready ? Math.max(...ratios) : 1;
  const mismatch = ready && Math.abs(ratios[0]/ratios[1]-1)>.01;
  return <div className="compare-stage">
    <div className="compare-space">
      <div className={"compare-images "+mode} data-ready={ready}
        style={{"--ratio":ratio,"--split":position+"%"}}>
        {pair.map(({frame,group},i)=>
          <img key={frame.url+":"+retry} src={frame.url} draggable={false}
            alt={letter(i)+" · "+group.name+" · "+frameTitle(frame,group)}
            onLoad={e=>{
              const img=e.currentTarget;
              const value=img.naturalWidth/img.naturalHeight;
              setSizes(prev=>({...prev,[frame.url]:value}));
            }}
            onError={()=>setSizes(prev=>({...prev,[frame.url]:0}))}/>)}
        {ready && slider && <Divider position={position} onMove={setPosition}/>}
      </div>
      {!ready && <div className="compare-message" role="status">
        {failure<0 ? "Loading previews…" : <>
          <ImageOff size={22}/>Preview {letter(failure)} couldn’t load.
          <button className="link" onClick={()=>{setSizes({});setRetry(n=>n+1);}}>Retry</button>
        </>}
      </div>}
    </div>
    {slider && mismatch && <p className="crop-note">Different aspect ratios. Both previews are centered to fit.</p>}
  </div>;
}

export function Comparison({initial,onDone}) {
  const [pair,setPair] = useState([{group:initial.group,frame:initial.frame},null]);
  const [choosing,setChoosing] = useState(1);
  const [mode,setMode] = useState("slider");
  const [position,setPosition] = useState(50);
  const different = pair[1] && pair[0].group.id!==pair[1].group.id;
  const swap = () => setPair(([a,b])=>[b,a]);
  function choose(item) {
    if (item.frame.url===pair[1-choosing].frame.url) return;
    setPair(pair.map((p,i)=>i===choosing ? item : p));
    setChoosing(null);
  }
  return <>
    {pair[1] && <Overlay className="compare-window" label="Compare previews" close={onDone}>
      <header className="compare-toolbar">
        <strong>{different ? "Compare previews" : pair[0].group.name}</strong>
        <div className="compare-modes" role="group" aria-label="Comparison view">
          <button aria-pressed={mode==="slider"} onClick={()=>setMode("slider")}><SquareSplitHorizontal size={17}/>Slider</button>
          <button aria-pressed={mode==="sides"} onClick={()=>setMode("sides")}><Columns2 size={17}/>Side by side</button>
        </div>
        <button className="primary" onClick={onDone}><Check size={16}/>Done</button>
      </header>
      <Images pair={pair} mode={mode} position={position} setPosition={setPosition}/>
      <footer className="pair-controls">
        {pair.map((item,i)=><button key={letter(i)} className="pair-choice"
          aria-label={"Change preview "+letter(i)} onClick={()=>setChoosing(i)}>
          <span className="pair-letter">{letter(i)}</span>
          <span className="mini"><Photo key={item.frame.url} src={item.frame.url}/></span>
          <Caption item={item} filenames={different}/><ChevronDown size={16}/>
        </button>)}
        <button className="icon swap" aria-label="Swap previews" title="Swap previews" onClick={swap}><Repeat2 size={20}/></button>
      </footer>
    </Overlay>}
    {choosing!==null && <Picker library={initial.library} pair={pair} side={choosing}
      cancel={pair[1] ? ()=>setChoosing(null) : onDone} select={choose}/>}
  </>;
}
