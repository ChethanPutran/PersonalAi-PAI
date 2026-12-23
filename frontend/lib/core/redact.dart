/// Log-safe form of a URL: the `token` (a JWT) and `ticket` (single use, ISS-0442) query values are replaced,
/// nothing else changes.
String redactUrl(Object url) =>
    url.toString().replaceAllMapped(RegExp(r'([?&](?:token|ticket)=)[^&#\s]+'), (m) => '${m[1]}<redacted>');
