"use client";

import dynamic from "next/dynamic";

const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
  loading: () => (
    <div className="flex h-[380px] items-center justify-center rounded-md border border-border bg-canvas font-mono text-xs text-text-muted">
      Loading editor...
    </div>
  ),
});

interface DiffViewerProps {
  value: string;
  height?: string;
  language?: string;
}

export function DiffViewer({ value, height = "420px", language = "diff" }: DiffViewerProps) {
  if (!value.trim()) {
    return (
      <div className="flex h-36 items-center justify-center rounded-md border border-border bg-canvas font-mono text-xs text-text-muted">
        No diff output recorded for this execution.
      </div>
    );
  }

  return (
    <div className="overflow-hidden rounded-md border border-border bg-canvas">
      <MonacoEditor
        height={height}
        language={language}
        theme="vs-dark"
        value={value}
        options={{
          readOnly: true,
          minimap: { enabled: false },
          fontSize: 12,
          fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
          scrollBeyondLastLine: false,
          lineNumbers: "on",
          wordWrap: "off",
          renderLineHighlight: "none",
          automaticLayout: true,
        }}
      />
    </div>
  );
}
