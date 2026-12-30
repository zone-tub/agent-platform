import { useCallback, useEffect, useMemo, useState, type DragEvent } from "react";
import { addEdge, Background, BackgroundVariant, Controls, Handle, MiniMap, Position, ReactFlow, ReactFlowProvider, useEdgesState, useNodesState, useReactFlow, type Connection, type NodeProps } from "@xyflow/react";
import { Activity, Bot, Boxes, Braces, Check, ChevronDown, CircleHelp, Command, Copy, Cpu, Download, GitBranch, Grip, Layers3, LockKeyhole, MoreHorizontal, PanelLeftClose, PanelRightClose, Play, Search, Settings2, ShieldCheck, Sparkles, Workflow, Zap, Save } from "lucide-react";
import type { NodeKind, WorkflowNode, WorkflowNodeData } from "./types";

const palette = [
 {kind:"trigger" as const,title:"Start trigger",description:"Start a workflow",icon:Zap,tone:"amber"},
 {kind:"agent" as const,title:"AI agent",description:"Reason and complete a task",icon:Bot,tone:"violet"},
 {kind:"tool" as const,title:"Tool",description:"Call an external capability",icon:Braces,tone:"blue"},
 {kind:"condition" as const,title:"Condition",description:"Branch based on a result",icon:GitBranch,tone:"orange"},
 {kind:"output" as const,title:"Output",description:"Return a final result",icon:Boxes,tone:"green"}
];
const initialNodes: WorkflowNode[] = [
 {id:"start",type:"workflow",position:{x:70,y:180},data:{kind:"trigger",title:"Workflow started",description:"Manual trigger"}},
 {id:"agent",type:"workflow",position:{x:360,y:150},data:{kind:"agent",title:"Research agent",description:"Find and summarize information",model:"gpt-4o",prompt:"Research the topic and return a concise, structured summary."}},
 {id:"condition",type:"workflow",position:{x:680,y:180},data:{kind:"condition",title:"Quality check",description:"Check summary completeness"}},
 {id:"output",type:"workflow",position:{x:990,y:180},data:{kind:"output",title:"Final response",description:"Return the approved summary"}}
];
const initialEdges = [
 {id:"e1",source:"start",target:"agent",animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}},
 {id:"e2",source:"agent",target:"condition",animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}},
 {id:"e3",source:"condition",target:"output",animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}}
];

function WorkflowCard({data,selected}:NodeProps<WorkflowNode>){
 const meta=palette.find(p=>p.kind===data.kind)??palette[1]; const Icon=meta.icon;
 return <div className={"workflow-node "+meta.tone+(selected?" selected":"")}>\n  <Handle type="target" position={Position.Left}/><Handle type="source" position={Position.Right}/>
  <div className="node-topline"><span className={"node-icon "+meta.tone}><Icon size={15}/></span><span className="node-type">{meta.title}</span><MoreHorizontal size={15} className="node-menu"/></div>
  <div className="node-title">{data.title}</div><div className="node-description">{data.description}</div>
  {data.kind==="agent"&&<div className="node-model"><Sparkles size={11}/>{data.model||"Choose model"}</div>}
  <div className="node-bottom"><span className="node-dot"/> Ready <span className="node-config">Configure <ChevronDown size={11}/></span></div>
 </div>;
}
const nodeTypes={workflow:WorkflowCard};

function Studio(){
 const [nodes,setNodes,onNodesChange]=useNodesState<WorkflowNode>(initialNodes);
 const [edges,setEdges,onEdgesChange]=useEdgesState(initialEdges);
 const [selectedId,setSelectedId]=useState<string|null>("agent");
 const [query,setQuery]=useState(""); const [toast,setToast]=useState("");
 const [leftOpen,setLeftOpen]=useState(true); const [rightOpen,setRightOpen]=useState(true);
 const [tab,setTab]=useState<"nodes"|"templates">("nodes");
 const [name,setName]=useState("Research & insight pipeline"); const [saved,setSaved]=useState(true);
 const {screenToFlowPosition,fitView}=useReactFlow<WorkflowNode>();
 const selected=nodes.find(n=>n.id===selectedId)??null;
 const filtered=useMemo(()=>palette.filter(p=>(p.title+" "+p.description).toLowerCase().includes(query.toLowerCase())),[query]);
 useEffect(()=>{const raw=localStorage.getItem("agent-platform-workflow");if(raw){try{const draft=JSON.parse(raw) as {nodes:WorkflowNode[];edges:typeof initialEdges;name?:string};if(draft.nodes?.length)setNodes(draft.nodes);if(draft.edges)setEdges(draft.edges);if(draft.name)setName(draft.name);}catch{/* Keep starter draft. */}}},[setNodes,setEdges]);
 useEffect(()=>{setSaved(false);},[nodes,edges,name]);
 const notify=(message:string)=>{setToast(message);window.setTimeout(()=>setToast(""),2500);};
 const connect=useCallback((connection:Connection)=>setEdges(current=>addEdge({...connection,animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}},current)),[setEdges]);
 const addNode=(kind:NodeKind,position?:{x:number;y:number})=>{const item=palette.find(p=>p.kind===kind)!;const id=kind+"-"+Date.now();const node:WorkflowNode={id,type:"workflow",position:position??{x:320+Math.random()*120,y:220+Math.random()*100},data:{kind,title:kind==="agent"?"New agent":item.title,description:item.description,model:"gpt-4o",prompt:""}};setNodes(current=>[...current,node]);setSelectedId(id);};
 const dragStart=(event:DragEvent,kind:NodeKind)=>{event.dataTransfer.setData("application/agent-node",kind);event.dataTransfer.effectAllowed="move";};
 const drop=(event:React.DragEvent)=>{event.preventDefault();const kind=event.dataTransfer.getData("application/agent-node") as NodeKind;if(palette.some(p=>p.kind===kind))addNode(kind,screenToFlowPosition({x:event.clientX,y:event.clientY}));};
 const update=(patch:Partial<WorkflowNodeData>)=>{if(selectedId)setNodes(current=>current.map(n=>n.id===selectedId?{...n,data:{...n.data,...patch}}:n));};
 const save=()=>{localStorage.setItem("agent-platform-workflow",JSON.stringify({name,nodes,edges}));setSaved(true);notify("Workflow draft saved on this device");};
 const exportJson=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify({name,nodes,edges},null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="agent-workflow.json";a.click();URL.revokeObjectURL(url);notify("Workflow JSON exported");};
 const duplicate=()=>{if(!selected)return;const copy={...selected,id:selected.id+"-copy-"+Date.now(),position:{x:selected.position.x+45,y:selected.position.y+65}};setNodes(current=>[...current,copy]);setSelectedId(copy.id);};
 const remove=()=>{setNodes(current=>current.filter(n=>n.id!==selectedId));setEdges(current=>current.filter(e=>e.source!==selectedId&&e.target!==selectedId));setSelectedId(null);};
 return <div className="app-shell">
  <header className="topbar"><div className="brand-lockup"><div className="brand-mark"><Workflow size={19}/></div><span className="brand-name">agent<span>platform</span></span><span className="brand-divider"/><span className="workspace-label">WORKSPACE <ChevronDown size={12}/></span></div>
   <div className="top-center"><span className="breadcrumb-muted">Workflows</span><span className="crumb-slash">/</span><input aria-label="Workflow name" value={name} onChange={e=>setName(e.target.value)}/></div>
   <div className="top-actions"><span className="save-state"><span className={"save-dot"+(saved?"":" unsaved")}/>{saved?"Saved":"Unsaved changes"}</span><button className="icon-button" title="Help"><CircleHelp size={17}/></button><button className="icon-button" title="Settings"><Settings2 size={17}/></button><div className="avatar">D</div></div>
  </header>
  <div className="studio-layout">
   {leftOpen&&<aside className="left-panel"><div className="panel-heading"><div><span className="eyebrow">BUILD</span><h2>Components</h2></div><button className="icon-button" onClick={()=>setLeftOpen(false)} title="Collapse panel"><PanelLeftClose size={16}/></button></div>
    <div className="panel-tabs"><button className={tab==="nodes"?"active":""} onClick={()=>setTab("nodes")}>Nodes</button><button className={tab==="templates"?"active":""} onClick={()=>setTab("templates")}>Templates <span className="soon-pill">Soon</span></button></div>
    {tab==="nodes"?<><div className="search-wrap"><Search size={15}/><input placeholder="Search components..." value={query} onChange={e=>setQuery(e.target.value)}/><kbd>/</kbd></div><div className="component-section"><div className="section-label">WORKFLOW BLOCKS <span>{filtered.length}</span></div>
     {filtered.map(item=>{const Icon=item.icon;return <button key={item.kind} className="component-item" draggable onDragStart={e=>dragStart(e,item.kind)} onClick={()=>addNode(item.kind)}><span className={"component-icon "+item.tone}><Icon size={16}/></span><span className="component-copy"><strong>{item.title}</strong><small>{item.description}</small></span><Grip size={14} className="drag-grip"/></button>;})}
     {!filtered.length&&<div className="empty-search">No components found.</div>}</div><div className="tip-card"><Sparkles size={15}/><strong>Build with intention</strong><p>Drag a component onto the canvas, then connect it to shape your agent workflow.</p></div></>:<div className="template-empty"><Layers3 size={24}/><strong>Templates are coming</strong><p>Reusable workflow blueprints will live here.</p></div>}
    <div className="panel-footer"><span className="online-indicator"/> Engine ready <span className="footer-version">v0.1.0</span></div>
   </aside>}
   <main className="canvas-area"><div className="canvas-toolbar"><div className="canvas-toolbar-left">{!leftOpen&&<button className="icon-button" onClick={()=>setLeftOpen(true)} title="Show components"><PanelLeftClose size={16}/></button>}<div className="canvas-mode"><Workflow size={14}/> Editor <ChevronDown size={12}/></div><span className="toolbar-separator"/><span className="node-count">{nodes.length} nodes <span>·</span> {edges.length} connections</span></div><div className="canvas-toolbar-right"><button className="icon-button" title="Duplicate selected" onClick={duplicate}><Copy size={15}/></button><button className="icon-button" title="Fit canvas" onClick={()=>fitView({padding:.22,duration:350})}><Command size={15}/></button>{!rightOpen&&<button className="icon-button" onClick={()=>setRightOpen(true)} title="Show inspector"><PanelRightClose size={16}/></button>}</div></div>
    <div className="canvas-viewport" onDrop={drop} onDragOver={e=>{e.preventDefault();e.dataTransfer.dropEffect="move";}}><div className="canvas-glow"/><ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} onNodesChange={onNodesChange} onEdgesChange={onEdgesChange} onConnect={connect} onNodeClick={(_,node)=>setSelectedId(node.id)} onPaneClick={()=>setSelectedId(null)} fitView fitViewOptions={{padding:.22}} minZoom={.2} maxZoom={1.6} proOptions={{hideAttribution:true}}><Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#283247"/><Controls position="bottom-left" showInteractive={false}/><MiniMap position="bottom-right" nodeColor={node=>{const kind=(node.data as WorkflowNodeData).kind;return ({trigger:"#d9a441",agent:"#8d7cf6",tool:"#5b9be9",condition:"#e38b53",output:"#53b88b"} as Record<string,string>)[kind]??"#777";}} maskColor="rgba(8,12,20,.78)"/></ReactFlow><div className="canvas-hint"><span className="hint-key">SPACE</span> + drag to pan <span className="hint-dot">·</span> Scroll to zoom</div></div>
    <div className="bottom-status"><div><span className="status-pulse"/> All systems operational</div><div><span>Canvas</span><span className="status-divider"/><span>Draft</span><span className="status-divider"/><span>Autosave local</span></div></div>
   </main>
   {rightOpen&&<aside className="right-panel"><div className="inspector-heading"><div><span className="eyebrow">CONFIGURATION</span><h2>Inspector</h2></div><button className="icon-button" onClick={()=>setRightOpen(false)} title="Collapse panel"><PanelRightClose size={16}/></button></div>
    {selected?<div className="inspector-content"><div className="selected-type"><span className={"component-icon "+(palette.find(p=>p.kind===selected.data.kind)?.tone??"violet")}>{(()=>{const Icon=palette.find(p=>p.kind===selected.data.kind)?.icon??Bot;return <Icon size={16}/>;})()}</span><div><strong>{palette.find(p=>p.kind===selected.data.kind)?.title}</strong><small>Node ID · {selected.id}</small></div><span className="ready-badge"><Check size={11}/> Ready</span></div>
     <div className="field-group"><label htmlFor="node-title">DISPLAY NAME</label><input id="node-title" value={selected.data.title} onChange={e=>update({title:e.target.value})}/></div><div className="field-group"><label htmlFor="node-description">DESCRIPTION</label><input id="node-description" value={selected.data.description} onChange={e=>update({description:e.target.value})}/></div>
     {selected.data.kind==="agent"?<><div className="inspector-divider"/><div className="subsection-title"><div><Cpu size={14}/><strong>Model settings</strong></div><span>AI CONFIG</span></div><div className="field-group"><label htmlFor="model-select">MODEL</label><div className="select-wrap"><select id="model-select" value={selected.data.model??"gpt-4o"} onChange={e=>update({model:e.target.value})}><option value="gpt-4o">GPT-4o</option><option value="gpt-4o-mini">GPT-4o mini</option><option value="gpt-4.1">GPT-4.1</option><option value="custom">Custom provider</option></select><ChevronDown size={14}/></div></div><div className="field-group"><label htmlFor="agent-prompt">SYSTEM INSTRUCTIONS</label><textarea id="agent-prompt" rows={7} value={selected.data.prompt??""} onChange={e=>update({prompt:e.target.value})} placeholder="Describe what this agent should do..."/><span className="field-hint">Give your agent a clear role, objective and output format.</span></div><div className="permission-row"><div><ShieldCheck size={15}/> Tool permissions</div><span className="permission-value">Configure <ChevronDown size={12}/></span></div><div className="permission-row"><div><LockKeyhole size={15}/> Human approval</div><span className="toggle-off">Off</span></div></>:<div className="node-help"><Sparkles size={15}/><p>Connect this block to other nodes to define how data moves through your workflow.</p></div>}
     <div className="inspector-bottom"><button className="delete-node" onClick={remove}>Delete node</button><span>Changes update the draft</span></div>
    </div>:<div className="inspector-empty"><div className="empty-icon"><Command size={20}/></div><strong>Select a node</strong><p>Choose a block on the canvas to inspect and configure its settings.</p></div>}
   </aside>}
  </div>
  <div className="floating-runbar"><div className="runbar-info"><span className="runbar-icon"><Activity size={15}/></span><div><strong>Workflow draft</strong><small>Ready to configure</small></div></div><button className="run-button" onClick={()=>notify("Execution connection is the next integration milestone")}><Play size={14} fill="currentColor"/> Run workflow</button><button className="save-button" onClick={save}><Save size={14}/> Save</button><button className="export-button" onClick={exportJson} title="Export workflow JSON"><Download size={15}/></button></div>
  {toast&&<div className="toast"><Check size={15}/>{toast}</div>}
 </div>;
}
export default function App(){return <ReactFlowProvider><Studio/></ReactFlowProvider>;}