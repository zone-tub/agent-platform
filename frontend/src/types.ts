import type { Node } from "@xyflow/react";
export type NodeKind = "trigger" | "agent" | "tool" | "condition" | "output";
export type WorkflowNodeData = { title: string; description: string; kind: NodeKind; model?: string; prompt?: string; conditionFieldPath?: string; conditionEquals?: string };
export type WorkflowNode = Node<WorkflowNodeData, "workflow">;