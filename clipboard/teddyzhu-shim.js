// Replacement for @teddyzhu/clipboard inside the copilot-wrapper image.
//
// Copilot CLI >=1.0.41 calls the clipboard via this native Rust addon
// instead of shelling out to wl-copy/xclip/xsel, which bypasses the
// container's safe clipboard proxy. This shim restores the previous
// behavior:
//   - writes are forwarded to the host through COPILOT_CLIPBOARD_FIFO
//   - reads return empty results (the safe bridge is write-only)
//
// When COPILOT_CLIPBOARD_FIFO is not set or unavailable, methods are
// graceful no-ops so Copilot's "Clipboard module not available" fallback
// path is not derailed.

"use strict";

const fs = require("fs");

function fifoPath() {
  const p = process.env.COPILOT_CLIPBOARD_FIFO;
  if (!p) return null;
  try {
    if (fs.statSync(p).isFIFO()) return p;
  } catch (_) {
    // missing or inaccessible
  }
  return null;
}

function writeToFifo(payload) {
  const p = fifoPath();
  if (!p) return false;
  try {
    fs.writeFileSync(p, payload);
    return true;
  } catch (_) {
    return false;
  }
}

function setText(text) {
  if (text == null) return;
  writeToFifo(String(text));
}

function setContents(contents) {
  if (!contents) return;
  if (typeof contents === "string") {
    setText(contents);
    return;
  }
  if (typeof contents.text === "string") {
    setText(contents.text);
  }
}

class ClipboardManager {
  setText(text) { setText(text); }
  setHtml(_html) { /* host bridge is text-only */ }
  setRichText(text) { setText(text); }
  setImage() { /* unsupported via bridge */ }
  setImageRaw() { /* unsupported via bridge */ }
  setBuffer() { /* unsupported via bridge */ }
  setFiles() { /* unsupported via bridge */ }
  clear() { /* no-op */ }

  // Reads are intentionally empty: the safe bridge is one-way (write only)
  // and there is no host clipboard accessible from inside the container.
  getText() { return ""; }
  getHtml() { return ""; }
  getRichText() { return ""; }
  getBuffer() { return Buffer.alloc(0); }
  getFiles() { return []; }
  getImage() { return null; }
  getImageData() { return { data: null, width: 0, height: 0 }; }
  getImageRaw() { return null; }
  getFullData() {
    return { available_formats: [], text: null, html: null, rtf: null, image: null, files: null, other: null };
  }
  isWaylandAvailable() { return false; }
}

class ClipboardListener {
  constructor() { this._watching = false; }
  watch(_callback) { this._watching = true; }
  stop() { this._watching = false; }
  isWatching() { return this._watching; }
  getListenerType() { return "copilot-wrapper-shim"; }
}

function clearClipboard() {}
function getClipboardBuffer() { return Buffer.alloc(0); }
function getClipboardFiles() { return []; }
function getClipboardHtml() { return ""; }
function getClipboardImage() { return null; }
function getClipboardImageData() { return { data: null, width: 0, height: 0 }; }
function getClipboardImageRaw() { return null; }
function getClipboardText() { return ""; }
function getFullClipboardData() {
  return { available_formats: [], text: null, html: null, rtf: null, image: null, files: null, other: null };
}
function isWaylandClipboardAvailable() { return false; }
function setClipboardBuffer() {}
function setClipboardContents(contents) { setContents(contents); }
function setClipboardFiles() {}
function setClipboardHtml() {}
function setClipboardImage() {}
function setClipboardImageRaw() {}
function setClipboardText(text) { setText(text); }

module.exports = {
  ClipboardListener,
  ClipboardManager,
  clearClipboard,
  getClipboardBuffer,
  getClipboardFiles,
  getClipboardHtml,
  getClipboardImage,
  getClipboardImageData,
  getClipboardImageRaw,
  getClipboardText,
  getFullClipboardData,
  isWaylandClipboardAvailable,
  setClipboardBuffer,
  setClipboardContents,
  setClipboardFiles,
  setClipboardHtml,
  setClipboardImage,
  setClipboardImageRaw,
  setClipboardText,
};
