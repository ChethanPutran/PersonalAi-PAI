/// Public keys this build trusts to sign update manifests: key id -> base64 raw 32-byte Ed25519 public key.
///
/// A build with no key here refuses every update (`no_trusted_keys`) and says why, instead of installing something
/// nobody vouched for. The release key is listed below.
///
/// To enable updates:
///   1. `pai-update-tool keygen` prints a public key, its key id and a private seed. The seed goes into the CI
///      secret `PAI_UPDATE_SIGNING_KEY` and never into git; only the PUBLIC key is added here.
///   2. Add the entry, e.g.
///        `const Map<String, String> kTrustedUpdateKeys = {`
///          '0123456789abcdef': 'BASE64_PUBLIC_KEY_FROM_KEYGEN',
///        };
///      The key id must be the first 16 hex characters of sha256(public key bytes); a mismatch is rejected when the
///      trust store is built.
///   3. Ship a new app build. Rotate by shipping the new key in a release signed with the old one.
///
/// Keep this identical to the keys in `device/src/pai_update/trusted_keys.json` if the same key signs both.
const Map<String, String> kTrustedUpdateKeys = {'47e69bc7e6bf6b3f': 'RicdEZgNOn179+RTJzGfiR28hgl4804B7a5VbIjpnUs='};
