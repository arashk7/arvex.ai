import React, { useEffect, useRef } from "react";
import { Compartment, EditorState } from "@codemirror/state";
import { EditorView, keymap, lineNumbers, highlightActiveLine } from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { defaultHighlightStyle, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { python } from "@codemirror/lang-python";

export function PythonEditor({ value, onChange, disabled }) {
  const element = useRef(null);
  const view = useRef(null);
  const editable = useRef(new Compartment());
  const settings = useRef(null);
  const loading = useRef(false);
  settings.current = { value, onChange, disabled };
  useEffect(() => {
    const nonce = document.querySelector('meta[name="editor-style-nonce"]')?.content;
    const instance = new EditorView({
      parent: element.current,
      state: EditorState.create({ doc: settings.current.value, extensions: [
        ...(nonce ? [EditorView.cspNonce.of(nonce)] : []),
        lineNumbers(), highlightActiveLine(), python(), indentOnInput(), history(),
        syntaxHighlighting(defaultHighlightStyle), keymap.of([...defaultKeymap, ...historyKeymap]),
        EditorView.contentAttributes.of({ "aria-label": "Python source", spellcheck: "false" }),
        editable.current.of(EditorState.readOnly.of(settings.current.disabled)),
        EditorView.updateListener.of(change => {
          if (change.docChanged && !loading.current) settings.current.onChange(change.state.doc.toString());
        }),
      ] }),
    });
    view.current = instance;
    return () => { view.current = null; instance.destroy(); };
  }, []);
  useEffect(() => {
    const instance = view.current;
    if (!instance || instance.state.doc.toString() === value) return;
    loading.current = true;
    try { instance.dispatch({ changes: { from: 0, to: instance.state.doc.length, insert: value } }); }
    finally { loading.current = false; }
  }, [value]);
  useEffect(() => {
    view.current?.dispatch({ effects: editable.current.reconfigure(EditorState.readOnly.of(disabled)) });
  }, [disabled]);
  return <div ref={element} className="python-editor" />;
}
