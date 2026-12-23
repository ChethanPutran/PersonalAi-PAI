// lib/auth/registration.dart
//
// Creating an account when the server controls who may join (invite codes, admin approval):
//
//   GET  /auth/registration   -> {mode: open | approval | invite_only}   (public)
//   POST /auth/register       {email, password, invite_code?}
//                             -> 200 the normal token (account active, signed in)
//                             -> 202 {pending_approval: true, email}  (account waits for an admin, no token)
//   POST /auth/login          -> 403 {detail: account_pending} while the account still waits

/// How the server lets new accounts in (`GET /auth/registration`).
enum RegistrationMode {
  /// Anyone can create an account; an invite code is optional.
  open('open'),

  /// Anyone can ask for an account, an administrator approves it (an invite code skips the wait).
  approval('approval'),

  /// Only someone with an invite code can create an account.
  inviteOnly('invite_only'),

  /// A value this app does not know: treated like [open] (the invite field stays optional, the server decides).
  unknown('');

  const RegistrationMode(this.wire);

  /// The value on the wire.
  final String wire;

  /// Tolerant parse: an unknown or missing value is [unknown], never a crash.
  static RegistrationMode fromWire(Object? wire) {
    final w = wire?.toString().toLowerCase();
    for (final v in RegistrationMode.values) {
      if (v != unknown && v.wire == w) return v;
    }
    return unknown;
  }

  /// The mode from the `GET /auth/registration` body.
  static RegistrationMode fromJson(Map<String, dynamic> j) => fromWire(j['mode']);

  /// The invite code must be given to create an account.
  bool get requiresInvite => this == inviteOnly;

  /// A new account without an invite code waits for an administrator.
  bool get needsApproval => this == approval;
}

/// The `POST /auth/register` answer when the account was created but waits for an administrator: no token, nobody
/// is signed in.
class PendingApproval {
  const PendingApproval({required this.email});

  /// The account's e-mail, as the server stored it.
  final String email;

  /// Null when [body] is not a "waiting for approval" answer (the normal token answer).
  static PendingApproval? fromRegisterBody(Map<String, dynamic> body) {
    if (body['pending_approval'] != true) return null;
    return PendingApproval(email: body['email']?.toString() ?? '');
  }
}

/// The invite code as it is sent: trimmed; null when nothing was typed (the key is then left out of the request).
/// Dashes, spaces and case are left alone: the server normalizes them.
String? normalizeInviteCode(String? raw) {
  final code = raw?.trim() ?? '';
  return code.isEmpty ? null : code;
}
