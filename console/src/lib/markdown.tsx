import type { JSX } from "react";

/**
 * A deliberately tiny Markdown renderer for `GET /api/reports/{incident_id}` (§9.14.3's
 * "report (rendered markdown)"). The reports it renders come from one place
 * (`roc/graph/nodes/outcome.py::_render_markdown`) and use only headers, bold, bullet lists,
 * inline code and plain paragraphs — so a hand-rolled parser covering exactly that is safer
 * (no `dangerouslySetInnerHTML`, nothing to sanitize) and lighter than a full Markdown library.
 */
function renderInline(text: string, key: number): JSX.Element {
  const parts: (string | JSX.Element)[] = [];
  const pattern = /(\*\*(.+?)\*\*|`(.+?)`)/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let i = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    if (match[2] !== undefined) {
      parts.push(<strong key={`b-${i++}`}>{match[2]}</strong>);
    } else if (match[3] !== undefined) {
      parts.push(
        <code key={`c-${i++}`} className="rounded bg-[var(--color-surface-raised)] px-1 font-mono-ids text-xs">
          {match[3]}
        </code>,
      );
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <p key={key} className="my-2 text-sm leading-relaxed">{parts}</p>;
}

export function Markdown({ text }: { text: string }): JSX.Element {
  const lines = text.split("\n");
  const blocks: JSX.Element[] = [];
  let list: string[] = [];
  let key = 0;

  function flushList() {
    if (list.length === 0) return;
    blocks.push(
      <ul key={key++} className="my-2 ml-4 list-disc space-y-1 text-sm">
        {list.map((item, i) => (
          <li key={i}>{renderInline(item, i).props.children}</li>
        ))}
      </ul>,
    );
    list = [];
  }

  for (const raw of lines) {
    const line = raw.trimEnd();
    if (line.startsWith("# ")) {
      flushList();
      blocks.push(
        <h1 key={key++} className="mt-4 mb-2 text-xl font-semibold">
          {line.slice(2)}
        </h1>,
      );
    } else if (line.startsWith("## ")) {
      flushList();
      blocks.push(
        <h2 key={key++} className="mt-4 mb-1 text-base font-semibold border-t border-[var(--color-border)] pt-3">
          {line.slice(3)}
        </h2>,
      );
    } else if (line.startsWith("- ")) {
      list.push(line.slice(2));
    } else if (line.trim() === "") {
      flushList();
    } else {
      flushList();
      blocks.push(renderInline(line, key++));
    }
  }
  flushList();

  return <div>{blocks}</div>;
}
