import React from 'react';

interface RtlInlineTextProps {
  text: string;
  onFootnoteClick?: (footnoteId: number) => void;
}

/**
 * Renders Hebrew RTL text while safely isolating English code citations
 * `(src/... -> ...)` in `<bdi dir="ltr">` and turning `[^N]` markers into
 * clickable superscript footnote links — with zero background shading.
 */
export const RtlInlineText: React.FC<RtlInlineTextProps> = ({ text, onFootnoteClick }) => {
  // Split on parenthesized non-Hebrew technical/comparison expressions or footnote markers [^N]
  const tokenRegex = /(\([^()\u0590-\u05FF]+\)|\[\^\d+\])/g;
  const parts = text.split(tokenRegex);

  return (
    <>
      {parts.map((part, idx) => {
        if (!part) return null;

        const fnMatch = part.match(/^\[\^(\d+)\]$/);
        if (fnMatch) {
          const fnNum = Number(fnMatch[1]);
          return (
            <sup key={idx} dir="ltr" className="mx-0.5 font-bold">
              <a
                href={`#fn-${fnNum}`}
                id={`fnref-${fnNum}-${idx}`}
                onClick={(e) => {
                  if (onFootnoteClick) {
                    e.preventDefault();
                    onFootnoteClick(fnNum);
                  }
                }}
                aria-label={`הערת שוליים ${fnNum}`}
                className="underline text-black hover:opacity-70"
              >
                [{fnNum}]
              </a>
            </sup>
          );
        }

        if (part.startsWith('(') && part.endsWith(')')) {
          const inner = part.slice(1, -1);
          return (
            <span key={idx}>
              (
              <bdi dir="ltr" className="font-mono text-[0.92em] font-semibold text-black">
                {inner}
              </bdi>
              )
            </span>
          );
        }

        return <React.Fragment key={idx}>{part}</React.Fragment>;
      })}
    </>
  );
};
