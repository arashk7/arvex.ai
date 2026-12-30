import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChevronDown, ChevronUp, Terminal as TerminalIcon } from "lucide-react";

const preference = "arvex-workbench-terminal-open";
const prefixes = { command: "$ ", operation: "› " };

export function WorkbenchTerminal({ api }) {
  const [open, setOpen] = useState(() => sessionStorage.getItem(preference) === "true");
  const [lines, setLines] = useState([]);
  const [error, setError] = useState("");
  const cursor = useRef(0);
  const transcript = useRef(null);
  const follow = useRef(true);

  function toggle() {
    sessionStorage.setItem(preference, String(!open));
    if (!open) follow.current = true;
    setOpen(!open);
  }

  useEffect(() => {
    if (!open) return;
    const request = new AbortController();
    let timer;
    async function read() {
      try {
        const snapshot = await api(`/v1/workbench/terminal?after=${cursor.current}`, {
          signal: request.signal,
        });
        if (request.signal.aborted) return;
        if (snapshot.lines.length) {
          cursor.current = snapshot.lines.at(-1).id;
          setLines(previous => [...(snapshot.dropped ? [] : previous), ...snapshot.lines].slice(-256));
        }
        setError("");
      } catch {
        if (!request.signal.aborted) setError("The Terminal connection was interrupted. Reconnecting…");
      } finally {
        if (!request.signal.aborted) timer = window.setTimeout(read, 700);
      }
    }
    read();
    return () => {
      request.abort();
      window.clearTimeout(timer);
    };
  }, [api, open]);

  useLayoutEffect(() => {
    if (transcript.current && follow.current) {
      transcript.current.scrollTop = transcript.current.scrollHeight;
    }
  }, [lines, open]);

  return <section className="workbench-terminal" aria-label="Workbench Terminal">
    <button type="button" className="workbench-terminal-toggle" aria-expanded={open}
      aria-controls="workbench-terminal-log" onClick={toggle}>
      <TerminalIcon size={15} aria-hidden="true" />
      Terminal
      {open ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronUp size={15} aria-hidden="true" />}
    </button>
    <div id="workbench-terminal-log" hidden={!open}>
      {error && <div className="workbench-terminal-status" role="status">{error}</div>}
      {open && <div className="workbench-terminal-log" ref={transcript} role="log" tabIndex={0}
        aria-label="Commands and output" onScroll={event => {
          const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
          follow.current = scrollHeight - scrollTop - clientHeight < 16;
        }}>
        {lines[0]?.id > 1 && <div className="workbench-terminal-status">Older output has been discarded.</div>}
        {!lines.length && <div className="workbench-terminal-status">Waiting for workbench output…</div>}
        {lines.map(line => <pre key={line.id} data-kind={line.kind}>{prefixes[line.kind] || ""}{line.text}</pre>)}
      </div>}
    </div>
  </section>;
}
