import {
  FLOW_DIAGRAM_STEPS,
  GUIDE_CHAPTERS,
  GUIDE_FOOTNOTES,
  GUIDE_METADATA,
  GuideChapter,
  GuideFootnote,
} from '../data/sirixSystemGuideHe';

/**
 * Escapes HTML special characters safely.
 */
export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Formats inline Hebrew text for RTL HTML export (Google Docs & Word compatible):
 * 1. Converts footnote markers `[^N]` into clickable superscript anchors `[N]`.
 * 2. Wraps English/code/formula tokens (such as `(src/quant_engine.py -> ...)` or `T_0`)
 *    inside `<span dir="ltr" style="unicode-bidi: embed; direction: ltr;">` so parentheses,
 *    underscores, and arrows (`->`) never flip or scramble in RTL paragraphs.
 * 3. Strictly uses NO background color (`background-color: transparent`).
 */
export function formatRtlInlineHtml(text: string): string {
  const escaped = escapeHtml(text);

  // Wrap parenthesized technical tokens, file paths, and comparisons (e.g. (>= $5.00), (src/... -> ...))
  // in <span dir="ltr"> so symbols like >=, <=, arrows, and slashes never mirror in RTL.
  const withLtrParentheses = escaped.replace(
    /\(([^()\u0590-\u05FF]+)\)/g,
    (_match, inner: string) =>
      `(<span dir="ltr" style="unicode-bidi: embed; direction: ltr; font-family: 'Courier New', monospace;">${inner}</span>)`
  );

  // Also wrap mixed parenthesized citations containing arrows ->
  const withCodeCitations = withLtrParentheses.replace(
    /\(([A-Za-z0-9_./:-]+(?:\s*-&gt;\s*[A-Za-z0-9_./:-]+)+)\)/g,
    (_match, citation: string) =>
      `(<span dir="ltr" style="unicode-bidi: embed; direction: ltr; font-family: 'Courier New', monospace; font-weight: 600;">${citation}</span>)`
  );

  // Replace footnote markers [^12] with RTL-safe superscript links
  return withCodeCitations.replace(
    /\[\^(\d+)\]/g,
    (_match, num: string) =>
      `<sup dir="ltr" style="unicode-bidi: embed; direction: ltr; font-size: 0.8em; font-weight: 700;"><a href="#fn-${num}" id="fnref-${num}" style="color: #111111; text-decoration: underline;">[${num}]</a></sup>`
  );
}

/**
 * Builds a complete, standalone RTL HTML document ready for Google Drive / Google Docs import
 * (`application/vnd.google-apps.document`) or standalone browser/Word viewing.
 *
 * Strictly enforces:
 * - Right-to-Left (`dir="rtl"`, `lang="he"`, `direction: rtl; text-align: right;`) on all blocks
 * - Zero background colors anywhere (`background: none; background-color: transparent;`)
 */
export function buildRtlHtmlDocument(
  chapters: GuideChapter[] = GUIDE_CHAPTERS,
  footnotes: GuideFootnote[] = GUIDE_FOOTNOTES
): string {
  const flowHtml = FLOW_DIAGRAM_STEPS.map(
    (step) => `
      <div dir="rtl" align="right" style="direction: rtl; text-align: right; margin-bottom: 10pt; padding-right: 10pt; border-right: 2px solid #222222;">
        <p dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 0 0 4pt 0; font-weight: 700; color: #000000;">
          ${escapeHtml(step.stage)} — ${escapeHtml(step.title)}
        </p>
        <ul dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 0 18pt 0 0; padding: 0;">
          ${step.details
            .map(
              (d) =>
                `<li dir="rtl" align="right" style="direction: rtl; text-align: right; margin-bottom: 3pt; color: #111111;">${formatRtlInlineHtml(d)}</li>`
            )
            .join('')}
        </ul>
      </div>`
  ).join('\n');

  const chaptersHtml = chapters
    .map((chapter) => {
      const introHtml = chapter.intro
        ? `<p dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 0 0 10pt 0; line-height: 1.65; color: #111111;">${formatRtlInlineHtml(chapter.intro)}</p>`
        : '';

      const subSectionsHtml = chapter.subSections
        .map((sub) => {
          const paragraphsHtml = sub.paragraphs
            .map(
              (p) =>
                `<p dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 0 0 8pt 0; line-height: 1.65; color: #111111;">${formatRtlInlineHtml(p)}</p>`
            )
            .join('\n');

          const formulasHtml =
            sub.formulas && sub.formulas.length > 0
              ? sub.formulas
                  .map(
                    (f) =>
                      `<p dir="ltr" align="left" style="direction: ltr; text-align: left; unicode-bidi: embed; font-family: 'Courier New', monospace; font-size: 10.5pt; margin: 6pt 0 10pt 0; padding: 6pt 10pt; border: 1px solid #333333; color: #000000;">${escapeHtml(f)}</p>`
                  )
                  .join('\n')
              : '';

          const bulletsHtml =
            sub.bullets && sub.bullets.length > 0
              ? `<ul dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 4pt 20pt 10pt 0; padding: 0;">
                  ${sub.bullets
                    .map(
                      (b) =>
                        `<li dir="rtl" align="right" style="direction: rtl; text-align: right; margin-bottom: 6pt; line-height: 1.6; color: #111111;">${formatRtlInlineHtml(b)}</li>`
                    )
                    .join('\n')}
                </ul>`
              : '';

          const numberedHtml =
            sub.numberedList && sub.numberedList.length > 0
              ? `<ol dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 4pt 20pt 10pt 0; padding: 0;">
                  ${sub.numberedList
                    .map(
                      (item) =>
                        `<li dir="rtl" align="right" style="direction: rtl; text-align: right; margin-bottom: 6pt; line-height: 1.6; color: #111111;">${formatRtlInlineHtml(item)}</li>`
                    )
                    .join('\n')}
                </ol>`
              : '';

          const tableHtml = sub.table
            ? `<table dir="rtl" align="right" width="100%" style="direction: rtl; text-align: right; border-collapse: collapse; width: 100%; margin: 10pt 0 14pt 0; border: 1px solid #222222;">
                <thead>
                  <tr>
                    ${sub.table.headers
                      .map(
                        (h) =>
                          `<th dir="rtl" align="right" style="direction: rtl; text-align: right; border: 1px solid #222222; padding: 6pt 8pt; font-weight: 700; color: #000000;">${formatRtlInlineHtml(h)}</th>`
                      )
                      .join('')}
                  </tr>
                </thead>
                <tbody>
                  ${sub.table.rows
                    .map(
                      (row) =>
                        `<tr>
                          ${row
                            .map(
                              (cell) =>
                                `<td dir="rtl" align="right" style="direction: rtl; text-align: right; border: 1px solid #222222; padding: 6pt 8pt; vertical-align: top; color: #111111;">${formatRtlInlineHtml(cell)}</td>`
                            )
                            .join('')}
                        </tr>`
                    )
                    .join('\n')}
                </tbody>
              </table>`
            : '';

          return `
            <div dir="rtl" align="right" style="direction: rtl; text-align: right; margin-top: 14pt; margin-bottom: 14pt;">
              <h3 dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 13pt; font-weight: 700; margin: 12pt 0 6pt 0; color: #000000;">
                ${escapeHtml(sub.title)}
              </h3>
              ${paragraphsHtml}
              ${formulasHtml}
              ${bulletsHtml}
              ${numberedHtml}
              ${tableHtml}
            </div>`;
        })
        .join('\n');

      return `
        <section id="${escapeHtml(chapter.id)}" dir="rtl" align="right" style="direction: rtl; text-align: right; margin-top: 22pt; margin-bottom: 22pt; padding-top: 12pt; border-top: 1px solid #333333;">
          <h2 dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 16pt; font-weight: 700; margin: 0 0 4pt 0; color: #000000;">
            ${escapeHtml(chapter.numberLabel)}: ${escapeHtml(chapter.title)}
          </h2>
          <p dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 11pt; font-style: italic; margin: 0 0 12pt 0; color: #333333;">
            ${escapeHtml(chapter.subtitle)}
          </p>
          ${introHtml}
          ${subSectionsHtml}
        </section>`;
    })
    .join('\n');

  const footnotesHtml = footnotes
    .map(
      (fn) => `
      <p id="fn-${fn.id}" dir="rtl" align="right" style="direction: rtl; text-align: right; margin: 0 0 6pt 0; font-size: 10pt; line-height: 1.55; color: #111111;">
        <strong dir="ltr" style="unicode-bidi: embed; direction: ltr;">[${fn.id}]</strong>
        <strong> ${escapeHtml(fn.term)}:</strong> ${escapeHtml(fn.explanation)}
        ${fn.analogy ? ` <em>(אנלוגיה: ${escapeHtml(fn.analogy)})</em>` : ''}
      </p>`
    )
    .join('\n');

  return `<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
  <meta charset="UTF-8" />
  <title>${escapeHtml(GUIDE_METADATA.title)}</title>
  <style>
    html, body {
      direction: rtl;
      text-align: right;
      unicode-bidi: embed;
      font-family: Arial, 'Heebo', 'Assistant', sans-serif;
      color: #000000;
      margin: 0;
      padding: 0;
    }
    h1, h2, h3, h4, p, ul, ol, li, table, th, td, div, section {
      direction: rtl;
      text-align: right;
    }
    table {
      border-collapse: collapse;
      width: 100%;
    }
    th, td {
      border: 1px solid #222222;
      padding: 6pt 8pt;
    }
  </style>
</head>
<body dir="rtl" align="right" style="direction: rtl; text-align: right; font-family: Arial, 'Heebo', 'Assistant', sans-serif; color: #000000;">
  <div dir="rtl" align="right" style="direction: rtl; text-align: right; max-width: 820px; margin: 0 auto; padding: 18pt;">
    <h1 dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 21pt; font-weight: 700; margin: 0 0 6pt 0; color: #000000;">
      ${escapeHtml(GUIDE_METADATA.title)}
    </h1>
    <p dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 11.5pt; margin: 0 0 16pt 0; color: #222222;">
      ${escapeHtml(GUIDE_METADATA.subtitle)}
    </p>

    <section id="flow-overview" dir="rtl" align="right" style="direction: rtl; text-align: right; margin-top: 16pt; margin-bottom: 22pt; padding-top: 12pt; border-top: 2px solid #000000;">
      <h2 dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 16pt; font-weight: 700; margin: 0 0 10pt 0; color: #000000;">
        תרשים זרימה: מחזור החיים היומי של SIRIX מקצה לקצה
      </h2>
      ${flowHtml}
    </section>

    ${chaptersHtml}

    <section id="footnotes-glossary" dir="rtl" align="right" style="direction: rtl; text-align: right; margin-top: 26pt; padding-top: 14pt; border-top: 2px solid #000000;">
      <h2 dir="rtl" align="right" style="direction: rtl; text-align: right; font-size: 16pt; font-weight: 700; margin: 0 0 10pt 0; color: #000000;">
        מילון מושגים והערות שוליים (בשפה פשוטה ובדוגמאות מחיי היומיום)
      </h2>
      ${footnotesHtml}
    </section>
  </div>
</body>
</html>`;
}

/**
 * Builds the RTL-friendly Markdown version of the guide.
 */
export function buildRtlMarkdownDocument(
  chapters: GuideChapter[] = GUIDE_CHAPTERS,
  footnotes: GuideFootnote[] = GUIDE_FOOTNOTES
): string {
  const lines: string[] = [];
  lines.push(`<div dir="rtl" align="right">\n`);
  lines.push(`# ${GUIDE_METADATA.title}\n`);
  lines.push(`> ${GUIDE_METADATA.subtitle}\n`);
  lines.push(`---\n`);
  lines.push(`## תרשים זרימה: מחזור החיים היומי של SIRIX מקצה לקצה\n`);

  for (const step of FLOW_DIAGRAM_STEPS) {
    lines.push(`### ${step.stage} — ${step.title}`);
    for (const d of step.details) {
      lines.push(`* ${d}`);
    }
    lines.push('');
  }

  for (const chapter of chapters) {
    lines.push(`---\n`);
    lines.push(`## ${chapter.numberLabel}: ${chapter.title}`);
    lines.push(`*${chapter.subtitle}*\n`);
    if (chapter.intro) {
      lines.push(`${chapter.intro}\n`);
    }
    for (const sub of chapter.subSections) {
      lines.push(`### ${sub.title}\n`);
      for (const p of sub.paragraphs) {
        lines.push(`${p}\n`);
      }
      if (sub.formulas && sub.formulas.length > 0) {
        for (const f of sub.formulas) {
          lines.push('```text');
          lines.push(f);
          lines.push('```\n');
        }
      }
      if (sub.bullets && sub.bullets.length > 0) {
        for (const b of sub.bullets) {
          lines.push(`* ${b}`);
        }
        lines.push('');
      }
      if (sub.numberedList && sub.numberedList.length > 0) {
        sub.numberedList.forEach((item, idx) => {
          lines.push(`${idx + 1}. ${item}`);
        });
        lines.push('');
      }
      if (sub.table) {
        lines.push(`| ${sub.table.headers.join(' | ')} |`);
        lines.push(`| ${sub.table.headers.map(() => ':---').join(' | ')} |`);
        for (const row of sub.table.rows) {
          lines.push(`| ${row.join(' | ')} |`);
        }
        lines.push('');
      }
    }
  }

  lines.push(`---\n`);
  lines.push(`## מילון מושגים והערות שוליים (בשפה פשוטה ובדוגמאות מחיי היומיום)\n`);
  for (const fn of footnotes) {
    const analogyPart = fn.analogy ? ` *(אנלוגיה: ${fn.analogy})*` : '';
    lines.push(`[^${fn.id}]: **${fn.term}:** ${fn.explanation}${analogyPart}`);
  }
  lines.push(`\n</div>\n`);
  return lines.join('\n');
}

export type DriveExportFormat = 'google-doc' | 'html' | 'markdown';

export interface MultipartDrivePayload {
  boundary: string;
  contentTypeHeader: string;
  body: string;
}

/**
 * Constructs a RFC 2387 multipart/related request body for Google Drive API v3
 * (`POST https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart`).
 *
 * When `format === 'google-doc'`, sets metadata `mimeType: 'application/vnd.google-apps.document'`
 * and uploads the RTL HTML content with `text/html; charset=UTF-8` so Google Drive
 * automatically converts it into a native RTL Google Doc with no background color.
 */
export function buildGoogleDriveMultipartBody(options: {
  fileName: string;
  format: DriveExportFormat;
  htmlContent?: string;
  markdownContent?: string;
}): MultipartDrivePayload {
  const boundary = 'sirix_rtl_drive_boundary_20261202';
  const cleanName = options.fileName.trim() || GUIDE_METADATA.defaultDriveFileName;

  let targetDriveMimeType = 'application/vnd.google-apps.document';
  let uploadContentMimeType = 'text/html; charset=UTF-8';
  let finalFileName = cleanName;
  let fileContent = options.htmlContent ?? buildRtlHtmlDocument();

  if (options.format === 'html') {
    targetDriveMimeType = 'text/html';
    uploadContentMimeType = 'text/html; charset=UTF-8';
    finalFileName = cleanName.endsWith('.html') ? cleanName : `${cleanName}.html`;
  } else if (options.format === 'markdown') {
    targetDriveMimeType = 'text/markdown';
    uploadContentMimeType = 'text/markdown; charset=UTF-8';
    finalFileName = cleanName.endsWith('.md') ? cleanName : `${cleanName}.md`;
    fileContent = options.markdownContent ?? buildRtlMarkdownDocument();
  }

  const metadata = {
    name: finalFileName,
    mimeType: targetDriveMimeType,
    description:
      'ספר מערכת מקיף: מנוע המסחר הכמותי האוטונומי SIRIX (Swing Quant Engine) — מותאם RTL וללא צבע רקע',
  };

  const multipartBody = [
    `--${boundary}`,
    'Content-Type: application/json; charset=UTF-8',
    '',
    JSON.stringify(metadata),
    `--${boundary}`,
    `Content-Type: ${uploadContentMimeType}`,
    '',
    fileContent,
    `--${boundary}--`,
    '',
  ].join('\r\n');

  return {
    boundary,
    contentTypeHeader: `multipart/related; boundary=${boundary}`,
    body: multipartBody,
  };
}
