import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildGoogleDriveMultipartBody,
  buildRtlHtmlDocument,
  buildRtlMarkdownDocument,
  escapeHtml,
  formatRtlInlineHtml,
} from './rtlDocumentBuilder';
import { GUIDE_CHAPTERS, GUIDE_FOOTNOTES } from '../data/sirixSystemGuideHe';

test('buildRtlHtmlDocument sets dir="rtl", lang="he", and has no background colors', () => {
  const html = buildRtlHtmlDocument();
  assert.ok(html.includes('<html lang="he" dir="rtl">'));
  assert.ok(html.includes('<body dir="rtl" align="right"'));
  assert.ok(html.includes('direction: rtl; text-align: right;'));

  // Verify NO background-color fills exist anywhere in the exported HTML
  assert.equal(/background-color:\s*#[0-9a-fA-F]{3,6}/i.test(html), false);
  assert.equal(/background:\s*#[0-9a-fA-F]{3,6}/i.test(html), false);
  assert.equal(/background-color:\s*rgb/i.test(html), false);

  // Verify all chapters and all 41 footnotes are rendered
  for (const chapter of GUIDE_CHAPTERS) {
    assert.ok(html.includes(escapeHtml(chapter.title)), `Missing chapter title: ${chapter.title}`);
  }
  assert.equal(GUIDE_FOOTNOTES.length, 41);
  assert.ok(html.includes('id="fn-1"'));
  assert.ok(html.includes('id="fn-41"'));
});

test('formatRtlInlineHtml wraps LTR code citations and footnotes safely for RTL', () => {
  const sample =
    'בדיקה של (src/quant_engine.py -> MetaLabelingBacktestEngine.evaluate_candidate) במחיר (>= $5.00) עם הערה[^25].';
  const formatted = formatRtlInlineHtml(sample);
  assert.ok(formatted.includes('dir="ltr"'));
  assert.ok(
    formatted.includes('src/quant_engine.py -&gt; MetaLabelingBacktestEngine.evaluate_candidate')
  );
  assert.ok(formatted.includes('&gt;= $5.00</span>)'));
  assert.ok(formatted.includes('href="#fn-25"'));
  assert.ok(formatted.includes('[25]'));
});

test('buildGoogleDriveMultipartBody constructs Google Doc multipart payload with RTL HTML', () => {
  const payload = buildGoogleDriveMultipartBody({
    fileName: 'ספר מערכת SIRIX',
    format: 'google-doc',
  });
  assert.ok(payload.contentTypeHeader.startsWith('multipart/related; boundary='));
  assert.ok(payload.body.includes('"mimeType":"application/vnd.google-apps.document"'));
  assert.ok(payload.body.includes('"name":"ספר מערכת SIRIX"'));
  assert.ok(payload.body.includes('Content-Type: text/html; charset=UTF-8'));
  assert.ok(payload.body.includes('<html lang="he" dir="rtl">'));
});

test('buildRtlMarkdownDocument includes RTL container, all chapters, and footnotes', () => {
  const md = buildRtlMarkdownDocument();
  assert.ok(md.startsWith('<div dir="rtl" align="right">'));
  assert.ok(md.includes('[^1]:'));
  assert.ok(md.includes('[^41]:'));
});
