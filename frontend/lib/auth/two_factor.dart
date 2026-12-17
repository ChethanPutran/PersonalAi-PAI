// lib/auth/two_factor.dart
//
// Two-step verification (PAI-SEC-014): after the password, sign-in asks for a 6-digit code from an authenticator
// app (RFC 6238 TOTP) or one of ten single-use recovery codes.
//
//   POST /auth/login                    -> {two_factor_required, challenge_token, expires_in} when it is on
//   POST /auth/login/two-factor         {challenge_token, code} -> the normal token
//   GET  /account/two-factor            {enabled, enabled_at, recovery_codes_left, setup_pending, required}
//   POST /account/two-factor/setup      {password} -> {secret, otpauth_uri, issuer, account, digits, period}
//   POST /account/two-factor/confirm    {code} -> {recovery_codes}
//   POST /account/two-factor/disable    {password, code}
//   POST /account/two-factor/recovery-codes {password, code} -> {recovery_codes}

import '../core/api/api_client.dart';

/// The first step's answer when the account has two-step verification on: no token yet, only a short-lived
/// challenge that the code step sends back.
class TwoFactorChallenge {
  const TwoFactorChallenge({required this.token, required this.email, this.expiresIn = 300});

  final String token;
  final String email;
  final int expiresIn;

  static TwoFactorChallenge? fromLoginBody(Map<String, dynamic> body) {
    if (body['two_factor_required'] != true) return null;
    return TwoFactorChallenge(
      token: body['challenge_token']?.toString() ?? '',
      email: body['email']?.toString() ?? '',
      expiresIn: (body['expires_in'] as num?)?.toInt() ?? 300,
    );
  }
}

/// The signed-in account's two-step state.
class TwoFactorStatus {
  const TwoFactorStatus({
    this.enabled = false,
    this.enabledAt,
    this.recoveryCodesLeft = 0,
    this.setupPending = false,
    this.required = false,
  });

  final bool enabled;
  final DateTime? enabledAt;
  final int recoveryCodesLeft;
  final bool setupPending;

  /// The server requires it for this account (an admin while `require_two_factor_for_admins` is on).
  final bool required;

  factory TwoFactorStatus.fromJson(Map<String, dynamic> j) => TwoFactorStatus(
    enabled: j['enabled'] == true,
    enabledAt: DateTime.tryParse(j['enabled_at']?.toString() ?? ''),
    recoveryCodesLeft: (j['recovery_codes_left'] as num?)?.toInt() ?? 0,
    setupPending: j['setup_pending'] == true,
    required: j['required'] == true,
  );
}

/// What the authenticator app needs: the key (grouped by four for typing) and the `otpauth://` link for the QR.
class TwoFactorSetup {
  const TwoFactorSetup({required this.secret, required this.otpauthUri, required this.account});

  final String secret;
  final String otpauthUri;
  final String account;

  factory TwoFactorSetup.fromJson(Map<String, dynamic> j) => TwoFactorSetup(
    secret: j['secret']?.toString() ?? '',
    otpauthUri: j['otpauth_uri']?.toString() ?? '',
    account: j['account']?.toString() ?? '',
  );
}

/// Plain words for the server's refusal codes (`TwoFactorRefusal` in `pai/security/two_factor.py`).
const twoFactorWords = <String, String>{
  'wrong_password': 'That password is not right.',
  'invalid_code': 'That code is not right. Check the time on your phone and try the newest code.',
  'too_many_attempts': 'Too many wrong codes. Wait five minutes and try again.',
  'challenge_expired': 'This sign-in took too long. Sign in again.',
  'two_factor_required_for_admins':
      'This server requires two-step verification for administrators, so it cannot be turned off.',
  'two_factor_already_enabled': 'Two-step verification is already on.',
  'two_factor_not_enabled': 'Two-step verification is off.',
  'two_factor_setup_not_started': 'Start again: the setup was not found.',
};

/// The words for an error from these calls.
String twoFactorMessage(Object e) {
  if (e is UnauthorizedException) return twoFactorWords[e.message] ?? e.message ?? 'Sign in again.';
  if (e is ApiException) {
    final b = e.body;
    final d = b is Map ? b['detail'] : null;
    if (d is String && twoFactorWords.containsKey(d)) return twoFactorWords[d]!;
    if (d is String && d.isNotEmpty) return d;
    if (e.statusCode == 429) return twoFactorWords['too_many_attempts']!;
    return 'The server said no (${e.statusCode}). Try again.';
  }
  return 'Check your connection and try again.';
}

/// Keeps only what a code can hold: digits for an app code, letters and digits (with the dash) for a recovery code.
String normalizeTwoFactorCode(String raw) => raw.replaceAll(RegExp(r'\s'), '').toUpperCase();

/// The account's own two-step calls (an authenticated client).
class TwoFactorService {
  TwoFactorService(this.api);

  final ApiClient api;

  static Map<String, dynamic> _map(Object? v) => v is Map ? Map<String, dynamic>.from(v) : const {};

  static List<String> _codes(Object? v) {
    final list = _map(v)['recovery_codes'];
    return list is List ? [for (final c in list) c.toString()] : const [];
  }

  Future<TwoFactorStatus> status() async => TwoFactorStatus.fromJson(_map(await api.get('/account/two-factor')));

  Future<TwoFactorSetup> setup(String password) async =>
      TwoFactorSetup.fromJson(_map(await api.post('/account/two-factor/setup', {'password': password})));

  /// Turns it on with the first code; returns the ten recovery codes (shown once).
  Future<List<String>> confirm(String code) async =>
      _codes(await api.post('/account/two-factor/confirm', {'code': normalizeTwoFactorCode(code)}));

  Future<void> disable({required String password, required String code}) async {
    await api.post('/account/two-factor/disable', {'password': password, 'code': normalizeTwoFactorCode(code)});
  }

  Future<List<String>> newRecoveryCodes({required String password, required String code}) async => _codes(
    await api.post('/account/two-factor/recovery-codes', {'password': password, 'code': normalizeTwoFactorCode(code)}),
  );
}
