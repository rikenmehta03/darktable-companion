import {useState} from "react";
import {ImageOff} from "lucide-react";

export const frameTitle = (f,group) => {
  if (f.kind==="export") return f.name;
  if (f.kind==="saved") return f.version.title === f.version.photo || f.version.title === f.version.photo.replace(/\.[^.]+$/,"") ? "Starting preview" : f.version.title;
  if (f.variant) return "Alternate preview";
  return group.frames.find(x=>x.version.key===f.version.key && !x.variant)===f ? "Latest preview" : "Earlier preview";
};

export function Photo({src,alt="",eager=false}) {
  const [failed,setFailed] = useState(false);
  if (failed) return <span className="no-image"><ImageOff size={24}/>Preview unavailable</span>;
  return <img alt={alt} src={src} decoding="async" loading={eager?"eager":"lazy"} onError={()=>setFailed(true)}/>;
}
