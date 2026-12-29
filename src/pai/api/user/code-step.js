/* The second sign-in step of the web pages (home, /login, Settings): the password was accepted, now ONLY the code is asked
   for (two-step verification, PAI-SEC-015). The page hides its password form and shows `form`, whose parts are marked
   data-cs="sub|label|input|submit|error|swap|back".
   window.PAICodeStep.mount(form, { onToken(token), onBack(message) }) -> { ask(challenge) }
   onBack: "Back to sign in", or the server ended this sign-in (too slow, too many wrong codes); message says why. */
(function () {
  "use strict";
  const DIGITS = 6;
  const MESSAGES = {
    invalid_code: "That code is not right. Check the time on your phone and try the newest code.",
    too_many_attempts: "Too many wrong codes. Wait five minutes, then sign in again.",
    challenge_expired: "This sign-in took too long. Sign in again.",
  };
  const OVER = ["challenge_expired", "too_many_attempts"];   // the server dropped this sign-in: start again

  function mount(form, { onToken, onBack }) {
    const part = name => form.querySelector(`[data-cs="${name}"]`);
    const input = part("input"), submit = part("submit");
    let challenge = null, recovery = false, sending = false;

    const fail = text => { part("error").textContent = text || ""; part("error").hidden = !text; };
    function show(useRecovery) {
      recovery = useRecovery;
      input.value = ""; fail("");
      input.placeholder = recovery ? "XXXX-XXXX" : "123456";
      input.inputMode = recovery ? "text" : "numeric";
      input.autocomplete = recovery ? "off" : "one-time-code";
      part("label").textContent = recovery ? "Recovery code" : "Code";
      part("sub").textContent = recovery ? "Enter one of the recovery codes you saved when you turned this on. Each works once."
                                         : "Enter the 6-digit code from your authenticator app.";
      part("swap").textContent = recovery ? "Use the code from your app" : "Use a recovery code";
      input.focus();
    }
    function leave(message) { challenge = null; input.value = ""; onBack(message || ""); }

    async function send() {
      const code = input.value.trim();
      if (sending) return;
      if (!code) { fail(recovery ? "Type a recovery code." : "Type the 6-digit code."); return; }
      sending = submit.disabled = true; fail("");
      try {
        const r = await fetch("/api/v1/auth/login/two-factor", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ challenge_token: challenge, code }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) {
          if (OVER.includes(d.detail)) { leave(MESSAGES[d.detail]); return; }
          throw new Error(MESSAGES[d.detail] || "Something went wrong. Please try again.");
        }
        input.value = "";
        await onToken(d.access_token);
      } catch (x) {
        fail(x.message === "Failed to fetch" ? "Can't reach the server." : x.message);
        input.select();
      } finally { sending = submit.disabled = false; }
    }

    form.addEventListener("submit", event => { event.preventDefault(); return send(); });
    input.addEventListener("input", () => { if (!recovery && input.value.replace(/\D/g, "").length === DIGITS) send(); });
    part("swap").addEventListener("click", () => show(!recovery));
    part("back").addEventListener("click", () => leave());
    return { ask(token) { challenge = token; show(false); } };
  }
  window.PAICodeStep = { mount };
})();
