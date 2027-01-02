import { useEffect } from "react";
import { useReactFlow } from "@xyflow/react";

// React Flow fits the view before these custom nodes are measured, which leaves the graph cropped.
// The editors rebuild their node list, so useNodesInitialized never reports true; read the measurements instead.
export function useInitialFit() {
  const flow = useReactFlow();
  useEffect(() => {
    let tries = 0;
    const timer = setInterval(() => {
      const nodes = flow.getNodes();
      const measured = nodes.length > 0 && nodes.every(({ id }) => flow.getInternalNode(id)?.measured?.width);
      if (!measured && ++tries < 60) return;
      clearInterval(timer);
      if (measured) flow.fitView({ padding: .18, maxZoom: 1.1 });
    }, 50);
    return () => clearInterval(timer);
  }, []);
}
