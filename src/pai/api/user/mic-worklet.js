// The web voice call's microphone tap: hands every captured block to the page, which resamples and sends it.
// A file of its own (not a blob: URL) so the chat page's Content-Security-Policy can stay script-src 'self' (ISS-0441).
class P extends AudioWorkletProcessor {
  process(i) {
    const c = i[0] && i[0][0];
    if (c) this.port.postMessage(c.slice(0));
    return true;
  }
}
registerProcessor("pai-mic", P);
