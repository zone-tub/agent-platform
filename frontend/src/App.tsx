import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react";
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
 return <div className={"workflow-node "+meta.tone+(selected?" selected":"")}>
  <Handle type="target" position={Position.Left}/><Handle type="source" position={Position.Right}/>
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
 const loadingSavedDefinition=useRef(false);
 const [connectionOpen,setConnectionOpen]=useState(false);
 const [apiBaseUrl,setApiBaseUrl]=useState(()=>localStorage.getItem("agent-platform-api-url")??"http://127.0.0.1:8000");
 const [apiKey,setApiKey]=useState("");
 const [task,setTask]=useState("Research the topic and provide a concise, structured summary.");
 const [maxConcurrency,setMaxConcurrency]=useState(10);
 const [workflowTimeoutSeconds,setWorkflowTimeoutSeconds]=useState<number|undefined>(undefined);
 const [connectionStatus,setConnectionStatus]=useState<"disconnected"|"checking"|"connected"|"error">("disconnected");
 type ExecutionEvent={name:string;timestamp:string;workflow_id:string;agent_id?:string|null;data?:Record<string,unknown>};
 type HistoryRun={execution_id:string;workflow_name:string;status:string;task:string;started_at:string;finished_at:string|null};
 type ExecutionResult={agent_id:string;output:unknown};
 type ApprovalRequest={approval_id:string;execution_id:string;agent_id:string;tool_name:string;arguments:Record<string,unknown>;status:string;created_at:string;resolved_at:string|null;decided_by:string|null};
 type AvailableTool={name:string;description:string;parameters:Record<string,unknown>;requires_approval:boolean};
 type SavedDefinition={name:string;version:number;created_at:string;definition:{agents:Array<{id:string;name:string;instructions:string;model?:string;tools?:string[];max_retries?:number;timeout_seconds?:number;depends_on?:string[]}>;max_concurrency?:number;timeout_seconds?:number;canvas?:{nodes:WorkflowNode[];edges:typeof initialEdges}}};
 const [savedDefinitions,setSavedDefinitions]=useState<SavedDefinition[]>([]);
 const [definitionsLoading,setDefinitionsLoading]=useState(false);
 const [availableTools,setAvailableTools]=useState<AvailableTool[]>([]);
 const [toolsLoading,setToolsLoading]=useState(false);
 const [definitionVersions,setDefinitionVersions]=useState<Record<string,Array<{version:number;created_at:string}>>>({});
 const [versionsLoadingFor,setVersionsLoadingFor]=useState<string|null>(null);
 const [expandedDefinition,setExpandedDefinition]=useState<string|null>(null);
 const [execution,setExecution]=useState<{id:string;status:string;error?:string;results?:ExecutionResult[];task?:string}|null>(null);
 const [executionEvents,setExecutionEvents]=useState<ExecutionEvent[]>([]);
 const [recentRuns,setRecentRuns]=useState<HistoryRun[]>([]);
 const [historyLoading,setHistoryLoading]=useState(false);
 const [approvals,setApprovals]=useState<ApprovalRequest[]>([]);
 const [approvalsLoading,setApprovalsLoading]=useState(false);
 const [approvalError,setApprovalError]=useState("");
 const [decidingApproval,setDecidingApproval]=useState<string|null>(null);
 const [running,setRunning]=useState(false);
 const [activeExecutionId,setActiveExecutionId]=useState<string|null>(null);
 const [activeOutputAgentIds,setActiveOutputAgentIds]=useState<string[]>([]);
 const [cancelling,setCancelling]=useState(false);
 const {screenToFlowPosition,fitView}=useReactFlow<WorkflowNode>();
 const selected=nodes.find(n=>n.id===selectedId)??null;
 const filtered=useMemo(()=>palette.filter(p=>(p.title+" "+p.description).toLowerCase().includes(query.toLowerCase())),[query]);
 useEffect(()=>{const raw=localStorage.getItem("agent-platform-workflow");if(raw){try{const draft=JSON.parse(raw) as {nodes:WorkflowNode[];edges:typeof initialEdges;name?:string;max_concurrency?:number;timeout_seconds?:number};if(draft.nodes?.length)setNodes(draft.nodes);if(draft.edges)setEdges(draft.edges);if(draft.name)setName(draft.name);if(draft.max_concurrency)setMaxConcurrency(draft.max_concurrency);if(draft.timeout_seconds)setWorkflowTimeoutSeconds(draft.timeout_seconds);}catch{/* Keep starter draft. */}}},[setNodes,setEdges]);
 useEffect(()=>{if(loadingSavedDefinition.current){loadingSavedDefinition.current=false;return;}setSaved(false);},[nodes,edges,name,maxConcurrency,workflowTimeoutSeconds]);
 const notify=(message:string)=>{setToast(message);window.setTimeout(()=>setToast(""),2500);};
 const connect=useCallback((connection:Connection)=>setEdges(current=>addEdge({...connection,animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}},current)),[setEdges]);
 const addNode=(kind:NodeKind,position?:{x:number;y:number})=>{const item=palette.find(p=>p.kind===kind)!;const id=kind+"-"+Date.now();const node:WorkflowNode={id,type:"workflow",position:position??{x:320+Math.random()*120,y:220+Math.random()*100},data:{kind,title:kind==="agent"?"New agent":item.title,description:item.description,model:"gpt-4o",prompt:"",conditionFieldPath:"approved",conditionEquals:"true",toolName:""}};setNodes(current=>[...current,node]);setSelectedId(id);};
 const dragStart=(event:DragEvent,kind:NodeKind)=>{event.dataTransfer.setData("application/agent-node",kind);event.dataTransfer.effectAllowed="move";};
 const drop=(event:React.DragEvent)=>{event.preventDefault();const kind=event.dataTransfer.getData("application/agent-node") as NodeKind;if(palette.some(p=>p.kind===kind))addNode(kind,screenToFlowPosition({x:event.clientX,y:event.clientY}));};
 const update=(patch:Partial<WorkflowNodeData>)=>{if(selectedId)setNodes(current=>current.map(n=>n.id===selectedId?{...n,data:{...n.data,...patch}}:n));};
 const save=()=>{localStorage.setItem("agent-platform-workflow",JSON.stringify({name,nodes,edges,max_concurrency:maxConcurrency,timeout_seconds:workflowTimeoutSeconds}));setSaved(true);notify("Workflow draft saved on this device");};
 const exportJson=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify({name,nodes,edges,max_concurrency:maxConcurrency,timeout_seconds:workflowTimeoutSeconds},null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="agent-workflow.json";a.click();URL.revokeObjectURL(url);notify("Workflow JSON exported");};
 const duplicate=()=>{if(!selected)return;const copy={...selected,id:selected.id+"-copy-"+Date.now(),position:{x:selected.position.x+45,y:selected.position.y+65}};setNodes(current=>[...current,copy]);setSelectedId(copy.id);};
 const remove=()=>{setNodes(current=>current.filter(n=>n.id!==selectedId));setEdges(current=>current.filter(e=>e.source!==selectedId&&e.target!==selectedId));setSelectedId(null);};
 const apiUrl=(path:string)=>apiBaseUrl.trim().replace(/\/+$/,"")+path;

 const loadAvailableTools=async()=>{
  if(!apiKey.trim())return;
  setToolsLoading(true);
  try{
   const response=await fetch(apiUrl("/tools"),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>[]);
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load tool catalog (${response.status})`);
   setAvailableTools(Array.isArray(payload)?payload:[]);
  }catch(error){notify(error instanceof Error?error.message:"Could not load tool catalog");}
  finally{setToolsLoading(false);}
 };
 const refreshDefinitions=async()=>{
  if(!apiKey.trim())return;
  setDefinitionsLoading(true);
  try{
   const response=await fetch(apiUrl("/workflows/definitions"),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>[]);
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load saved workflows (${response.status})`);
   setSavedDefinitions(Array.isArray(payload)?payload:[]);
  }catch(error){notify(error instanceof Error?error.message:"Could not load saved workflows");}
  finally{setDefinitionsLoading(false);}
 };
 const loadDefinitionVersions=async(definitionName:string)=>{
  if(expandedDefinition===definitionName){setExpandedDefinition(null);return;}
  setExpandedDefinition(definitionName);
  setVersionsLoadingFor(definitionName);
  try{
   const response=await fetch(apiUrl("/workflows/definitions/"+encodeURIComponent(definitionName)+"/versions"),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>[]);
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load versions (${response.status})`);
   setDefinitionVersions(current=>({...current,[definitionName]:Array.isArray(payload)?payload:[]}));
  }catch(error){notify(error instanceof Error?error.message:"Could not load definition versions");}
  finally{setVersionsLoadingFor(null);}
 };
 const buildAgentPayload=()=>{
  const agentNodes=nodes.filter(node=>node.data.kind==="agent");
  if(!agentNodes.length)throw new Error("Add at least one AI agent before saving or running");
  const agentIds=new Set(agentNodes.map(node=>node.id));
  return agentNodes.map(node=>{
   if(node.data.timeoutSeconds!==undefined&&(!Number.isFinite(node.data.timeoutSeconds)||node.data.timeoutSeconds<=0))throw new Error(`Agent "${node.data.title}" timeout must be greater than zero.`);
   const linkedConditions=nodes.filter(candidate=>candidate.data.kind==="condition"&&edges.some(edge=>edge.source===candidate.id&&edge.target===node.id));
   if(linkedConditions.length>1)throw new Error(`Agent "${node.data.title}" has more than one condition node. Use one condition per agent for now.`);
   const dependencies=edges.filter(edge=>agentIds.has(edge.source)&&edge.target===node.id).map(edge=>edge.source);
   let condition:undefined|{source_agent_id:string;field_path:string;equals:unknown};
   if(linkedConditions.length===1){
    const conditionNode=linkedConditions[0];
    const sources=edges.filter(edge=>edge.target===conditionNode.id&&agentIds.has(edge.source));
    if(sources.length!==1)throw new Error(`Condition "${conditionNode.data.title}" must have exactly one incoming AI agent connection.`);
    const fieldPath=conditionNode.data.conditionFieldPath?.trim();
    if(!fieldPath)throw new Error(`Condition "${conditionNode.data.title}" needs an output field path.`);
    const rawExpected=conditionNode.data.conditionEquals??"true";
    let expected:unknown=rawExpected;
    try{expected=JSON.parse(rawExpected);}catch{/* Treat non-JSON text as a literal string. */}
    condition={source_agent_id:sources[0].source,field_path:fieldPath,equals:expected};
    dependencies.push(sources[0].source);
   }
   return {
    id:node.id,name:node.data.title.trim()||node.id,
    instructions:node.data.prompt?.trim()||node.data.description||"Complete the workflow task.",
    model:node.data.model&&node.data.model!=="custom"?node.data.model:undefined,
    tools:(()=>{
     const attached=edges.filter(edge=>edge.source===node.id).map(edge=>nodes.find(candidate=>candidate.id===edge.target)).filter((candidate):candidate is WorkflowNode=>candidate?.data.kind==="tool");
     if(attached.some(candidate=>!candidate.data.toolName))throw new Error(`Every Tool node connected to "${node.data.title}" must have a registered tool selected.`);
     return [...new Set([...(node.data.tools??[]),...attached.map(candidate=>candidate.data.toolName!).filter(Boolean)])];
    })(),
    max_retries:node.data.maxRetries??0,
    timeout_seconds:node.data.timeoutSeconds,
    depends_on:[...new Set(dependencies)],
    ...(condition?{condition}:{})
   };
  });
 };
 const saveDefinitionToApi=async()=>{
  if(!apiKey.trim()){setConnectionOpen(true);notify("Connect to the API to save a reusable definition");return;}
  if(workflowTimeoutSeconds!==undefined&&(!Number.isFinite(workflowTimeoutSeconds)||workflowTimeoutSeconds<=0)){notify("Workflow timeout must be greater than zero");return;}
  let agents;
  try{agents=buildAgentPayload();}catch(error){notify(error instanceof Error?error.message:"Invalid workflow graph");return;}
  const workflowName=name.trim()||"Untitled workflow";
  const existing=savedDefinitions.some(item=>item.name===workflowName);
  const path=existing?"/workflows/definitions/"+encodeURIComponent(workflowName):"/workflows/definitions";
  try{
   const response=await fetch(apiUrl(path),{
    method:existing?"PUT":"POST",
    headers:{Authorization:"Bearer "+apiKey,"Content-Type":"application/json"},
    body:JSON.stringify({name:workflowName,mode:"graph",agents,max_concurrency:maxConcurrency,timeout_seconds:workflowTimeoutSeconds,canvas:{nodes,edges}})
   });
   const payload=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not save workflow (${response.status})`);
   localStorage.setItem("agent-platform-workflow",JSON.stringify({name,nodes,edges,max_concurrency:maxConcurrency,timeout_seconds:workflowTimeoutSeconds}));
   setSaved(true);
   await refreshDefinitions();
   notify(`Saved ${workflowName} as version ${payload.version}`);
  }catch(error){notify(error instanceof Error?error.message:"Could not save workflow definition");}
 };
 const loadDefinition=async(definitionName:string,version?:number)=>{
  try{
   const versionPath=version===undefined?"":"/versions/"+version;
   const response=await fetch(apiUrl("/workflows/definitions/"+encodeURIComponent(definitionName)+versionPath),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load workflow (${response.status})`);
   const definition=payload.definition as SavedDefinition["definition"];
   let nextNodes:WorkflowNode[]=definition.canvas?.nodes??[];
   let nextEdges=definition.canvas?.edges??[];
   if(!nextNodes.length){
    nextNodes=definition.agents.map((agent,index)=>({
     id:agent.id,type:"workflow",position:{x:100+(index%3)*300,y:120+Math.floor(index/3)*190},
     data:{kind:"agent",title:agent.name,description:agent.instructions,model:agent.model??"gpt-4o",prompt:agent.instructions,tools:agent.tools??[],maxRetries:agent.max_retries??0,timeoutSeconds:agent.timeout_seconds}
    }));
    nextEdges=definition.agents.flatMap(agent=>(agent.depends_on??[]).map(source=>({
     id:`edge-${source}-${agent.id}`,source,target:agent.id,animated:true,style:{stroke:"#8277ef",strokeWidth:1.8}
    })));
   }
   loadingSavedDefinition.current=true;
   setName(payload.name??definitionName);setNodes(nextNodes);setEdges(nextEdges);setMaxConcurrency(definition.max_concurrency??10);setWorkflowTimeoutSeconds(definition.timeout_seconds??undefined);
   setSelectedId(nextNodes[0]?.id??null);
   localStorage.setItem("agent-platform-workflow",JSON.stringify({name:payload.name??definitionName,nodes:nextNodes,edges:nextEdges,max_concurrency:definition.max_concurrency??10,timeout_seconds:definition.timeout_seconds}));
   setSaved(true);setConnectionOpen(false);
   notify(`Loaded ${definitionName} · version ${payload.version}`);
  }catch(error){notify(error instanceof Error?error.message:"Could not load workflow definition");}
 };
 const loadRecentRuns=async()=>{
  if(!apiKey.trim())return;
  setHistoryLoading(true);
  try{
   const response=await fetch(apiUrl("/workflows/runs?limit=10"),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>[]);
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load run history (${response.status})`);
   setRecentRuns(Array.isArray(payload)?payload:[]);
  }catch(error){notify(error instanceof Error?error.message:"Could not load run history");}
  finally{setHistoryLoading(false);}
 };
 const loadApprovals=async(executionId:string)=>{
  if(!apiKey.trim())return;
  setApprovalsLoading(true);setApprovalError("");
  try{
   const response=await fetch(apiUrl("/workflows/runs/"+encodeURIComponent(executionId)+"/approvals"),{headers:{Authorization:"Bearer "+apiKey}});
   const payload=await response.json().catch(()=>[]);
   if(!response.ok){
    if(response.status===403){setApprovalError("This API key does not have an approval role. Use a key with the required approver or admin role.");setApprovals([]);return;}
    throw new Error(typeof payload.detail==="string"?payload.detail:`Could not load approvals (${response.status})`);
   }
   setApprovals(Array.isArray(payload)?payload:[]);
  }catch(error){setApprovalError(error instanceof Error?error.message:"Could not load approvals");}
  finally{setApprovalsLoading(false);}
 };
 const decideApproval=async(approvalId:string,approved:boolean)=>{
  if(decidingApproval)return;
  setDecidingApproval(approvalId);
  try{
   const response=await fetch(apiUrl("/workflows/approvals/"+encodeURIComponent(approvalId)+"/decision"),{
    method:"POST",headers:{Authorization:"Bearer "+apiKey,"Content-Type":"application/json"},
    body:JSON.stringify({approved})
   });
   const payload=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Approval decision failed (${response.status})`);
   notify(approved?"Tool action approved":"Tool action rejected");
   if(execution?.id)await loadApprovals(execution.id);
   if(execution?.id){
    const detailResponse=await fetch(apiUrl("/workflows/runs/"+encodeURIComponent(execution.id)),{headers:{Authorization:"Bearer "+apiKey}});
    if(detailResponse.ok){const detail=await detailResponse.json();setExecution(current=>current?{...current,status:detail.status,error:detail.error??undefined,results:detail.results??[],task:detail.task}:current);}
   }
  }catch(error){notify(error instanceof Error?error.message:"Could not submit approval decision");}
  finally{setDecidingApproval(null);}
 };
 const viewHistoricalRun=async(run:HistoryRun)=>{
  try{
   const [detailResponse,eventsResponse]=await Promise.all([
    fetch(apiUrl("/workflows/runs/"+encodeURIComponent(run.execution_id)),{headers:{Authorization:"Bearer "+apiKey}}),
    fetch(apiUrl("/workflows/runs/"+encodeURIComponent(run.execution_id)+"/events/history"),{headers:{Authorization:"Bearer "+apiKey}})
   ]);
   const detail=await detailResponse.json().catch(()=>({}));
   const events=await eventsResponse.json().catch(()=>[]);
   if(!detailResponse.ok)throw new Error(typeof detail.detail==="string"?detail.detail:`Could not load execution (${detailResponse.status})`);
   if(!eventsResponse.ok)throw new Error("Could not load execution event history");
   setExecution({id:run.execution_id,status:detail.status,error:detail.error??undefined,results:detail.results??[],task:detail.task});
   setActiveOutputAgentIds([]);
   setExecutionEvents(Array.isArray(events)?events:[]);
   await loadApprovals(run.execution_id);
   notify("Loaded execution details");
  }catch(error){notify(error instanceof Error?error.message:"Could not load execution details");}
 };
 const connectApi=async()=>{
  if(!apiBaseUrl.trim()||!apiKey.trim()){notify("Enter the API URL and bearer key first");return;}
  setConnectionStatus("checking");
  try{
   const response=await fetch(apiUrl("/workflows/runs?limit=1"),{headers:{Authorization:"Bearer "+apiKey}});
   if(!response.ok)throw new Error(response.status===401?"API key was rejected":response.status===503?"API authentication or runtime is not configured":`API returned ${response.status}`);
   localStorage.setItem("agent-platform-api-url",apiBaseUrl.trim().replace(/\/+$/,""));
   setConnectionStatus("connected");notify("Connected to Agent Platform API");void loadRecentRuns();void refreshDefinitions();void loadAvailableTools();
  }catch(error){setConnectionStatus("error");notify(error instanceof Error?error.message:"Could not connect to API");}
 };
 const cancelWorkflow=async()=>{
  if(!activeExecutionId||cancelling)return;
  setCancelling(true);
  try{
   const response=await fetch(apiUrl("/workflows/runs/"+encodeURIComponent(activeExecutionId)),{
    method:"DELETE",headers:{Authorization:"Bearer "+apiKey}
   });
   const payload=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Cancellation failed (${response.status})`);
   if(!payload.cancelled){notify("The workflow is no longer active");return;}
   notify("Cancellation requested");
  }catch(error){notify(error instanceof Error?error.message:"Could not cancel workflow");}
  finally{setCancelling(false);}
 };
 const runWorkflow=async()=>{
  if(!apiKey.trim()){notify("Add your bearer API key in connection settings");return;}
  if(!task.trim()){notify("Enter a task for this workflow");return;}
  if(workflowTimeoutSeconds!==undefined&&(!Number.isFinite(workflowTimeoutSeconds)||workflowTimeoutSeconds<=0)){notify("Workflow timeout must be greater than zero");return;}
  let agents;
  try{agents=buildAgentPayload();}catch(error){notify(error instanceof Error?error.message:"Invalid workflow graph");return;}
  const outputNodeIds=new Set(nodes.filter(node=>node.data.kind==="output").map(node=>node.id));
  setActiveOutputAgentIds([...new Set(edges.filter(edge=>outputNodeIds.has(edge.target)&&agents.some(agent=>agent.id===edge.source)).map(edge=>edge.source))]);
  setRunning(true);setExecution(null);setExecutionEvents([]);setActiveExecutionId(null);
  try{
   const response=await fetch(apiUrl("/workflows/runs"),{
    method:"POST",headers:{Authorization:"Bearer "+apiKey,"Content-Type":"application/json"},
    body:JSON.stringify({name:name.trim()||"Untitled workflow",task:task.trim(),mode:"graph",agents,max_concurrency:maxConcurrency,timeout_seconds:workflowTimeoutSeconds})
   });
   const payload=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(typeof payload.detail==="string"?payload.detail:`Workflow request failed (${response.status})`);
   const executionId=String(payload.execution_id);
   setExecution({id:executionId,status:"queued"});setActiveExecutionId(executionId);notify("Workflow execution started");
   setApprovals([]);setApprovalError("");void loadApprovals(executionId);
   const executionPath="/workflows/runs/"+encodeURIComponent(executionId);
   const seenEvents=new Set<string>();
   const appendEvents=(events:ExecutionEvent[])=>{
    const fresh=events.filter(event=>{
     const key=JSON.stringify(event);
     if(seenEvents.has(key))return false;
     seenEvents.add(key);return true;
    });
    if(fresh.length)setExecutionEvents(current=>[...current,...fresh].slice(-100));
   };
   const terminalStatuses=new Set(["completed","failed","cancelled","timed_out","interrupted"]);
   const applySnapshot=(snapshot:{status:string;error?:string;results?:ExecutionResult[];task?:string})=>{
    setExecution({id:executionId,status:snapshot.status,error:snapshot.error??undefined,results:snapshot.results??[],task:snapshot.task});
   };
   // Read the durable history first so events emitted between POST and stream
   // connection are not missed. The SSE endpoint replays history too; dedupe it.
   try{
    const historyResponse=await fetch(apiUrl(executionPath+"/events/history"),{
     headers:{Authorization:"Bearer "+apiKey}
    });
    if(historyResponse.ok){
     const history=await historyResponse.json() as ExecutionEvent[];
     appendEvents(history);
    }
   }catch{/* The stream and status polling remain available if history is unreachable. */}
   try{
    const streamResponse=await fetch(apiUrl(executionPath+"/events"),{
     headers:{Authorization:"Bearer "+apiKey,Accept:"text/event-stream"}
    });
    if(!streamResponse.ok)throw new Error(`Event stream returned ${streamResponse.status}`);
    if(!streamResponse.body)throw new Error("This browser does not support streaming execution events");
    const reader=streamResponse.body.getReader();
    const decoder=new TextDecoder();
    let buffer="";
    const consumeBlock=(block:string)=>{
     const data=block.split(/\r?\n/).filter(line=>line.startsWith("data:")).map(line=>line.slice(5).trimStart()).join("\n");
     if(!data)return;
     try{
      const event=JSON.parse(data) as ExecutionEvent;
      appendEvents([event]);
      if(event.name==="tool.approval.requested"||event.name==="tool.approval.resolved")void loadApprovals(executionId);
      if(event.name==="workflow.started")setExecution(current=>current?{...current,status:"running"}:current);
      if(event.name==="workflow.completed")setExecution(current=>current?{...current,status:"completed"}:current);
      if(event.name==="workflow.failed")setExecution(current=>current?{...current,status:"failed"}:current);
     }catch{/* Ignore malformed frames without terminating the stream. */}
    };
    try{
     while(true){
      const {value,done}=await reader.read();
      if(done)break;
      buffer+=decoder.decode(value,{stream:true});
      const blocks=buffer.split(/\r?\n\r?\n/);
      buffer=blocks.pop()??"";
      for(const block of blocks)consumeBlock(block);
     }
     buffer+=decoder.decode();
     if(buffer.trim())consumeBlock(buffer);
    }finally{await reader.cancel().catch(()=>undefined);}
   }catch{
    // A transient stream failure must not turn a healthy workflow into a failed UI run.
   }
   // SSE is the primary live path. If it disconnects before a terminal event,
   // poll the durable snapshot until the worker reaches a final state.
   let snapshotResponse=await fetch(apiUrl(executionPath),{headers:{Authorization:"Bearer "+apiKey}});
   let snapshot=await snapshotResponse.json().catch(()=>({}));
   if(!snapshotResponse.ok)throw new Error(typeof snapshot.detail==="string"?snapshot.detail:`Could not read execution status (${snapshotResponse.status})`);
   applySnapshot(snapshot);
   for(let attempt=0;!terminalStatuses.has(String(snapshot.status))&&attempt<180;attempt++){
    await new Promise(resolve=>window.setTimeout(resolve,1000));
    snapshotResponse=await fetch(apiUrl(executionPath),{headers:{Authorization:"Bearer "+apiKey}});
    snapshot=await snapshotResponse.json().catch(()=>({}));
    if(!snapshotResponse.ok)throw new Error(typeof snapshot.detail==="string"?snapshot.detail:`Could not refresh execution status (${snapshotResponse.status})`);
    applySnapshot(snapshot);
   }
   if(!terminalStatuses.has(String(snapshot.status))){
    notify("Run is still active. Reopen the run to check its status.");
   }else{
    notify(snapshot.status==="completed"?"Workflow completed":`Workflow ${snapshot.status}`);
   }
   void loadRecentRuns();
  }catch(error){notify(error instanceof Error?error.message:"Workflow execution failed");}
  finally{setRunning(false);setActiveExecutionId(null);setCancelling(false);}
 };

 return <div className="app-shell">
  <header className="topbar"><div className="brand-lockup"><div className="brand-mark"><Workflow size={19}/></div><span className="brand-name">agent<span>platform</span></span><span className="brand-divider"/><span className="workspace-label">WORKSPACE <ChevronDown size={12}/></span></div>
   <div className="top-center"><span className="breadcrumb-muted">Workflows</span><span className="crumb-slash">/</span><input aria-label="Workflow name" value={name} onChange={e=>setName(e.target.value)}/></div>
   <div className="top-actions"><span className="save-state"><span className={"save-dot"+(saved?"":" unsaved")}/>{saved?"Saved":"Unsaved changes"}</span><button className="icon-button" title="Help"><CircleHelp size={17}/></button><button className="icon-button" title="API connection settings" onClick={()=>setConnectionOpen(true)}><Settings2 size={17}/></button><div className="avatar">D</div></div>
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
     {selected.data.kind==="agent"?<><div className="inspector-divider"/><div className="subsection-title"><div><Cpu size={14}/><strong>Model settings</strong></div><span>AI CONFIG</span></div><div className="field-group"><label htmlFor="model-select">MODEL</label><div className="select-wrap"><select id="model-select" value={selected.data.model??"gpt-4o"} onChange={e=>update({model:e.target.value})}><option value="gpt-4o">GPT-4o</option><option value="gpt-4o-mini">GPT-4o mini</option><option value="gpt-4.1">GPT-4.1</option><option value="custom">Custom provider</option></select><ChevronDown size={14}/></div></div><div className="field-group"><label htmlFor="agent-prompt">SYSTEM INSTRUCTIONS</label><textarea id="agent-prompt" rows={7} value={selected.data.prompt??""} onChange={e=>update({prompt:e.target.value})} placeholder="Describe what this agent should do..."/><span className="field-hint">Give your agent a clear role, objective and output format.</span></div><div className="inspector-divider"/><div className="subsection-title"><div><Settings2 size={14}/><strong>Execution limits</strong></div><span>RELIABILITY</span></div><div className="field-group"><label htmlFor="agent-retries">MAX RETRIES</label><input id="agent-retries" type="number" min="0" step="1" value={selected.data.maxRetries??0} onChange={e=>update({maxRetries:Math.max(0,Math.floor(Number(e.target.value)||0))})}/><span className="field-hint">Additional attempts after a failed agent call.</span></div><div className="field-group"><label htmlFor="agent-timeout">TIMEOUT (SECONDS)</label><input id="agent-timeout" type="number" min="0.1" step="1" value={selected.data.timeoutSeconds??""} onChange={e=>update({timeoutSeconds:e.target.value===""?undefined:Number(e.target.value)})} placeholder="Use workflow default"/><span className="field-hint">Leave empty to use the engine default.</span></div><div className="inspector-divider"/><div className="subsection-title"><div><ShieldCheck size={14}/><strong>Tool access</strong></div><span>ALLOWLIST</span></div><div className="tool-options">{toolsLoading?<span className="field-hint">Loading registered tools…</span>:availableTools.length?availableTools.map(tool=><label className="tool-option" key={tool.name}><input type="checkbox" checked={(selected.data.tools??[]).includes(tool.name)} onChange={event=>update({tools:event.target.checked?[...new Set([...(selected.data.tools??[]),tool.name])]: (selected.data.tools??[]).filter(name=>name!==tool.name)})}/><span><strong>{tool.name}</strong><small>{tool.description}</small></span>{tool.requires_approval&&<em>Approval</em>}</label>):<span className="field-hint">No tools are registered and globally allowed in this runtime.</span>}</div><div className="permission-row"><div><LockKeyhole size={15}/> Human approval</div><span className="toggle-off">Managed by tool policy</span></div></>:selected.data.kind==="tool"?<><div className="inspector-divider"/><div className="subsection-title"><div><Braces size={14}/><strong>Tool binding</strong></div><span>REGISTERED TOOL</span></div><div className="field-group"><label htmlFor="tool-node-select">TOOL</label><div className="select-wrap"><select id="tool-node-select" value={selected.data.toolName??""} onChange={event=>{const tool=availableTools.find(item=>item.name===event.target.value);update({toolName:event.target.value,title:tool?tool.name:"Tool",description:tool?.description??"Call an external capability"});}}><option value="">Choose a registered tool</option>{availableTools.map(tool=><option key={tool.name} value={tool.name}>{tool.name}</option>)}</select><ChevronDown size={14}/></div>{availableTools.length===0&&<span className="field-hint">Connect to an API runtime with registered and globally permitted tools.</span>}</div><div className="node-help"><Sparkles size={15}/><p>Connect this Tool node from an AI agent. The agent receives it in its tool allowlist and decides when to call it. Approval requirements are enforced by the runtime.</p></div></>:selected.data.kind==="condition"?<><div className="inspector-divider"/><div className="subsection-title"><div><GitBranch size={14}/><strong>Condition rule</strong></div><span>BRANCH</span></div><div className="field-group"><label htmlFor="condition-field-path">SOURCE OUTPUT FIELD</label><input id="condition-field-path" value={selected.data.conditionFieldPath??"approved"} onChange={e=>update({conditionFieldPath:e.target.value})} placeholder="e.g. approved or review.status"/></div><div className="field-group"><label htmlFor="condition-equals">EXPECTED VALUE (JSON OR TEXT)</label><input id="condition-equals" value={selected.data.conditionEquals??"true"} onChange={e=>update({conditionEquals:e.target.value})} placeholder="true, 5, or approved"/></div><div className="node-help"><Sparkles size={15}/><p>Connect one AI agent into this condition, then connect the condition to the agent that should run only when the rule matches.</p></div></>:selected.data.kind==="output"?<div className="node-help"><Sparkles size={15}/><p>Connect one or more AI agent nodes to this Output node. Their results will be highlighted as workflow outputs after execution.</p></div>:<div className="node-help"><Sparkles size={15}/><p>Connect this block to other nodes to define how data moves through your workflow.</p></div>}
     <div className="inspector-bottom"><button className="delete-node" onClick={remove}>Delete node</button><span>Changes update the draft</span></div>
    </div>:<div className="inspector-empty"><div className="empty-icon"><Command size={20}/></div><strong>Select a node</strong><p>Choose a block on the canvas to inspect and configure its settings.</p></div>}
   </aside>}
  </div>
  <div className="floating-runbar"><div className="runbar-info"><span className="runbar-icon"><Activity size={15}/></span><div><strong>Workflow draft</strong><small>Ready to configure</small></div></div><button className="run-button" disabled={running} onClick={()=>setConnectionOpen(true)}><Play size={14} fill="currentColor"/> {running?"Running…":"Run workflow"}</button><button className="save-button" onClick={save}><Save size={14}/> Local save</button><button className="save-button" onClick={saveDefinitionToApi}><Save size={14}/> Save to API</button><button className="export-button" onClick={exportJson} title="Export workflow JSON"><Download size={15}/></button></div>
  {connectionOpen&&<div className="modal-backdrop" role="presentation" onMouseDown={event=>{if(event.target===event.currentTarget&&!running)setConnectionOpen(false);}}>
   <section className="connection-modal" role="dialog" aria-modal="true" aria-labelledby="connection-title">
    <div className="modal-heading"><div><span className="eyebrow">ENGINE CONNECTION</span><h2 id="connection-title">Run workflow</h2></div><button className="icon-button" onClick={()=>setConnectionOpen(false)} disabled={running} aria-label="Close"><span>×</span></button></div>
    <p className="modal-description">Connect to your FastAPI server, then submit the agent nodes on this canvas as a graph workflow.</p>
    <div className="field-group"><label htmlFor="api-url">API BASE URL</label><input id="api-url" value={apiBaseUrl} onChange={event=>{setApiBaseUrl(event.target.value);setConnectionStatus("disconnected");}} placeholder="http://127.0.0.1:8000"/></div>
    <div className="field-group"><label htmlFor="api-key">BEARER API KEY</label><input id="api-key" type="password" autoComplete="off" value={apiKey} onChange={event=>{setApiKey(event.target.value);setConnectionStatus("disconnected");setAvailableTools([]);}} placeholder="Paste your API key"/></div>
    <div className="connection-line"><span className={"connection-indicator "+connectionStatus}/>{connectionStatus==="connected"?"API connection verified":connectionStatus==="checking"?"Checking API…":connectionStatus==="error"?"Connection failed":"Not connected"}<button className="secondary-action" disabled={connectionStatus==="checking"||running} onClick={connectApi}>Test connection</button></div>
    <div className="field-group task-field"><label htmlFor="workflow-task">WORKFLOW TASK</label><textarea id="workflow-task" rows={3} value={task} onChange={event=>setTask(event.target.value)} placeholder="What should the agents accomplish?"/></div><div className="workflow-runtime-settings"><div className="field-group"><label htmlFor="workflow-concurrency">MAX CONCURRENT AGENTS</label><input id="workflow-concurrency" type="number" min="1" step="1" value={maxConcurrency} onChange={event=>setMaxConcurrency(Math.max(1,Math.floor(Number(event.target.value)||1)))}/><span className="field-hint">Upper limit for agents running at the same time.</span></div><div className="field-group"><label htmlFor="workflow-timeout">WORKFLOW TIMEOUT (SECONDS)</label><input id="workflow-timeout" type="number" min="0.1" step="1" value={workflowTimeoutSeconds??""} onChange={event=>setWorkflowTimeoutSeconds(event.target.value===""?undefined:Number(event.target.value))} placeholder="No workflow timeout"/><span className="field-hint">Leave empty for no workflow-level timeout.</span></div></div>
    <div className="integration-note">Only AI agent nodes are submitted. Trigger, tool, condition and output blocks remain visual-only in this integration milestone. Agent-to-agent connections become execution dependencies.</div>
    {execution&&<div className="execution-status"><span>Latest run</span><strong>{execution.status}</strong><small>{execution.id}</small>{execution.error&&<p>{execution.error}</p>}</div>}
    {executionEvents.length>0&&<div className="event-feed"><div className="event-feed-heading"><strong>Live execution events</strong><span>{executionEvents.length} received</span></div><div className="event-feed-list">{executionEvents.slice().reverse().map((event,index)=><div className="event-row" key={event.timestamp+event.name+index}><span className="event-marker"/><div><strong>{event.name.replace(/\./g," · ")}</strong><small>{event.agent_id?("Agent: "+event.agent_id):new Date(event.timestamp).toLocaleTimeString()}</small></div></div>)}</div></div>}
    {execution?.results&&activeOutputAgentIds.length>0&&<div className="history-results"><strong>Workflow outputs</strong>{execution.results.filter(result=>activeOutputAgentIds.includes(result.agent_id)).length===0?<p className="history-empty">No connected output agent produced a result.</p>:execution.results.filter(result=>activeOutputAgentIds.includes(result.agent_id)).map(result=><div className="history-result" key={result.agent_id}><span>{result.agent_id}</span><pre>{typeof result.output==="string"?result.output:JSON.stringify(result.output,null,2)}</pre></div>)}</div>}
    {execution?.results&&execution.results.length>0&&<div className="history-results"><strong>Agent outputs</strong>{execution.results.map(result=><div className="history-result" key={result.agent_id}><span>{result.agent_id}</span><pre>{typeof result.output==="string"?result.output:JSON.stringify(result.output,null,2)}</pre></div>)}</div>}
    <div className="approval-section"><div className="approval-heading"><strong>Human approvals</strong><button className="secondary-action" disabled={approvalsLoading||!execution?.id} onClick={()=>execution&&loadApprovals(execution.id)}>{approvalsLoading?"Loading…":"Refresh"}</button></div>{approvalError?<p className="approval-note">{approvalError}</p>:approvals.length===0?<p className="approval-note">No approval requests for this execution.</p>:<div className="approval-list">{approvals.map(item=><div className="approval-card" key={item.approval_id}><div className="approval-card-top"><div><strong>{item.tool_name}</strong><small>Agent · {item.agent_id}</small></div><span className={"approval-status "+item.status}>{item.status.replace(/_/g," ")}</span></div><pre>{JSON.stringify(item.arguments,null,2)}</pre>{item.status==="pending"&&<div className="approval-actions"><button disabled={decidingApproval!==null} onClick={()=>decideApproval(item.approval_id,false)}>Reject</button><button disabled={decidingApproval!==null} onClick={()=>decideApproval(item.approval_id,true)}>{decidingApproval===item.approval_id?"Submitting…":"Approve"}</button></div>}{item.decided_by&&<small className="approval-decider">Decided by {item.decided_by}</small>}</div>)}</div>}</div>
    <div className="history-section"><div className="history-heading"><strong>Saved workflow definitions</strong><button className="secondary-action" disabled={definitionsLoading||!apiKey.trim()} onClick={refreshDefinitions}>{definitionsLoading?"Loading…":"Refresh"}</button></div>{savedDefinitions.length===0?<p className="history-empty">No saved definitions loaded. Test the API connection, then refresh.</p>:<div className="history-list">{savedDefinitions.map(item=><div className="definition-history-item" key={item.name}><div className="history-item"><span className="history-item-main"><strong>{item.name}</strong><small>Latest · version {item.version}</small></span><button className="secondary-action" onClick={()=>loadDefinition(item.name)}>Load latest</button><button className="secondary-action" disabled={versionsLoadingFor===item.name} onClick={()=>loadDefinitionVersions(item.name)}>{versionsLoadingFor===item.name?"Loading…":expandedDefinition===item.name?"Hide versions":"Versions"}</button></div>{expandedDefinition===item.name&&<div className="history-list">{(definitionVersions[item.name]??[]).map(version=><button className="history-item" key={version.version} onClick={()=>loadDefinition(item.name,version.version)}><span className="history-item-main"><strong>Version {version.version}</strong><small>{new Date(version.created_at).toLocaleString()}</small></span><span className="history-status completed">Load</span></button>)}</div>}</div>)}</div>}</div>
    <div className="history-section"><div className="history-heading"><strong>Recent executions</strong><button className="secondary-action" disabled={historyLoading||!apiKey.trim()} onClick={loadRecentRuns}>{historyLoading?"Loading…":"Refresh"}</button></div>{recentRuns.length===0?<p className="history-empty">No recent runs loaded. Refresh to view execution history.</p>:<div className="history-list">{recentRuns.map(run=><button className={"history-item"+(execution?.id===run.execution_id?" selected":"")} key={run.execution_id} disabled={running} onClick={()=>viewHistoricalRun(run)}><span className="history-item-main"><strong>{run.workflow_name}</strong><small>{run.task}</small></span><span className={"history-status "+run.status}>{run.status}</span></button>)}</div>}</div>
    <div className="modal-actions">{running&&<button className="cancel-action" disabled={cancelling||!activeExecutionId} onClick={cancelWorkflow}>{cancelling?"Cancelling…":"Cancel run"}</button>}<button className="secondary-action" onClick={()=>setConnectionOpen(false)} disabled={running}>Close</button><button className="run-button" disabled={running||!apiKey.trim()||!task.trim()} onClick={runWorkflow}>{running?"Executing…":"Start execution"} <Play size={13} fill="currentColor"/></button></div>
   </section>
  </div>}
  {toast&&<div className="toast"><Check size={15}/>{toast}</div>}
 </div>;
}
export default function App(){return <ReactFlowProvider><Studio/></ReactFlowProvider>;}