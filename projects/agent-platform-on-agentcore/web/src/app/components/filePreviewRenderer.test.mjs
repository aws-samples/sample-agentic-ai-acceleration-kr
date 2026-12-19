/**
 * A .docx must not fall through to the extracted-text preview.
 *
 * The text extraction is what made the panel show a docx as one flat run of
 * paragraphs — no headings, no bold, no lists, and pipe-joined table rows that
 * markdown renders as literal text.
 *
 * Run: node --test src/app/components/filePreviewRenderer.test.mjs
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { fileFillsPanel, fileRendererFor, cardShowsImage } from "./filePreviewRenderer.mjs";

test("docx, pdf and pptx render in the browser", () => {
  assert.equal(fileRendererFor("보고서.docx"), "docx");
  assert.equal(fileRendererFor("report.pdf"), "pdf");
  assert.equal(fileRendererFor("실적.pptx"), "pptx");
});

test("the extension is matched case-insensitively", () => {
  assert.equal(fileRendererFor("REPORT.DOCX"), "docx");
  assert.equal(fileRendererFor("Report.Pdf"), "pdf");
  assert.equal(fileRendererFor("실적.PPTX"), "pptx");
});

test("raster images render in the browser", () => {
  assert.equal(fileRendererFor("wikipedia-amazon-bedrock.png"), "image");
  assert.equal(fileRendererFor("photo.JPG"), "image");
  assert.equal(fileRendererFor("chart.webp"), "image");
});

test("formats with a server preview keep it", () => {
  assert.equal(fileRendererFor("결과.xlsx"), null);
  assert.equal(fileRendererFor("data.csv"), null);
  assert.equal(fileRendererFor("메모.txt"), null);
});

test("a missing or extensionless filename has no renderer", () => {
  assert.equal(fileRendererFor(undefined), null);
  assert.equal(fileRendererFor("Makefile"), null);
});

test("html files fill the panel like html artifacts; documents flow", () => {
  assert.equal(fileFillsPanel("agent-usage-dashboard.html"), true);
  assert.equal(fileFillsPanel("index.HTM"), true);
  assert.equal(fileFillsPanel("report.docx"), false);
  assert.equal(fileFillsPanel(undefined), false);
});

/* A harness browser screenshot never reaches the chat as an image: the built-in
   browser tool answers "Screenshot saved as /home/output/x.png" and InvokeHarness
   carries only text and json. The file is swept into an artifact after the turn,
   and its card was a filename — the picture sat one click away. */
test("an image file's card shows the picture itself", () => {
  assert.equal(
    cardShowsImage({ kind: "file", filename: "20250101_example_com.png", sizeBytes: 76084 }),
    true,
  );
  assert.equal(cardShowsImage({ kind: "file", filename: "shot.JPG" }), true);
});

test("other files, and other kinds, keep the plain card", () => {
  assert.equal(cardShowsImage({ kind: "file", filename: "report.docx" }), false);
  assert.equal(cardShowsImage({ kind: "svg", filename: "logo.png" }), false);
  assert.equal(cardShowsImage({ kind: "file" }), false);
});

test("an image that was never stored, or is too large to inline, keeps the plain card", () => {
  assert.equal(cardShowsImage({ kind: "file", filename: "a.png", stored: false }), false);
  assert.equal(
    cardShowsImage({ kind: "file", filename: "a.png", sizeBytes: 9 * 1024 * 1024 }),
    false,
  );
});
