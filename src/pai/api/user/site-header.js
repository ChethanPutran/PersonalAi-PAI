/* The site header's account part, shared by every user web page (markup: site-header.html, served in place of
   <!-- pai:site-header -->). A page calls PaiSiteHeader.signedIn(profile) once it knows who is signed in, or
   PaiSiteHeader.signedOut(); onSignOut(fn) replaces the default sign-out (drop the token, go home). */
(function () {
  "use strict";
  var TOKEN_KEY = "pai.settings.token";
  var handler = null;
  var $ = function (id) { return document.getElementById(id); };
  function initials(name) {
    return name.trim().split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map(function (w) { return w[0].toUpperCase(); }).join("") || "?";
  }
  function show(signedIn) {
    if ($("qacct")) $("qacct").hidden = !signedIn;
    if ($("qacct-in")) $("qacct-in").hidden = signedIn;
  }
  window.PaiSiteHeader = {
    /** The account menu for this person (profile from /api/v1/account/profile). */
    signedIn: function (profile) {
      var email = (profile && profile.email) || "";
      var name = (profile && profile.display_name) || email.split("@")[0] || "Your account";
      if ($("qacct-av")) $("qacct-av").textContent = initials(name);
      if ($("qacct-t")) $("qacct-t").textContent = name;
      if ($("qacct-who")) $("qacct-who").textContent = email;
      show(true);
    },
    /** The "Sign in" link; href is where it goes (default: the sign-in page). */
    signedOut: function (href) {
      if (href && $("qacct-in")) $("qacct-in").href = href;
      show(false);
    },
    onSignOut: function (fn) { handler = fn; },
  };
  // Signed out in another tab of this browser profile (the token is shared through localStorage): reload, and the page
  // shows its signed-out state instead of failing on its next call. key null = all of this site's storage was cleared.
  window.addEventListener("storage", function (e) {
    if ((e.key === TOKEN_KEY || e.key === null) && !e.newValue && e.storageArea === localStorage) location.reload();
  });
  document.addEventListener("click", function (e) {
    var out = e.target.closest && e.target.closest("#qacct-out");
    if (out) {
      if ($("qacct")) $("qacct").open = false;
      if (handler) { handler(); return; }
      try { sessionStorage.removeItem(TOKEN_KEY); localStorage.removeItem(TOKEN_KEY); } catch (err) { /* storage off */ }
      location.replace("/");
      return;
    }
    // A click anywhere else closes an open account menu.
    var acct = $("qacct");
    if (acct && acct.open && !acct.contains(e.target)) acct.open = false;
  });
})();
