import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../config/app_config.dart';
import '../core/api/api_client.dart';
import 'registration.dart';
import 'two_factor.dart';

/// Authentication service.
///
/// Uses an internal [ApiClient] for every `/auth/*` call, so URL
/// construction, host normalization, `/api/v1` prefixing, and
/// error handling are all shared with the rest of the app.
///
/// The internal client is **unauthenticated** — login and register
/// are pre-auth endpoints. The shared app-level `ApiClient` (created
/// with `auth: this`) is what other services use once a token exists.
/// Keeping them separate avoids the circular dependency that would
/// result from an authenticated client being used to obtain its own
/// token.
class AuthService extends ChangeNotifier {
  static const _tag = '[AuthService]';
  static const _tokenKey = 'auth_token';
  static const _userIdKey = 'auth_user_id';
  static const _emailKey = 'auth_email';

  /// Host-only base URL. Normalized so `/api/v1` never sneaks in here.
  late final String baseUrl;

  /// Unauthenticated client for `/auth/login` and `/auth/register`.
  late final ApiClient _api;

  AuthService({String? baseUrl}) {
    this.baseUrl = _normalizeHostOnly(baseUrl ?? AppConfig.baseUrl);
    _api = ApiClient(baseUrl: this.baseUrl);
  }

  static String _normalizeHostOnly(String url) {
    var s = url.trim();
    while (s.endsWith('/')) {
      s = s.substring(0, s.length - 1);
    }
    final match = RegExp(r'/api/v\d+$').firstMatch(s);
    if (match != null) {
      debugPrint(
        '$_tag WARNING: baseUrl contains "/api/v1" — stripping to host-only. '
        'Set API_BASE_URL to the host (e.g. http://10.0.2.2:8000).',
      );
      s = s.substring(0, match.start);
    }
    return s;
  }

  // -----------------------------------------------------------------
  // Session state
  // -----------------------------------------------------------------

  String? _token;
  String? _userId;
  String? _email;
  bool _loginInFlight = false;

  String? get token => _token;
  String? get userId => _userId;
  String? get email => _email;
  bool get isAuthenticated => _token != null && _userId != null;

  // -----------------------------------------------------------------
  // Session persistence
  // -----------------------------------------------------------------

  Future<void> restore() async {
    final prefs = await SharedPreferences.getInstance();
    _token = prefs.getString(_tokenKey);
    _userId = prefs.getString(_userIdKey);
    _email = prefs.getString(_emailKey);

    debugPrint('$_tag restored session: user=$_userId');
    notifyListeners();
  }

  /// Keeps the session for this run; with [remember] (the default) it is also saved, so the next start is signed in.
  /// Without it any session saved earlier is removed: "Keep me signed in" unticked means the next start asks again.
  Future<void> _persist(String token, String userId, String email, {bool remember = true}) async {
    _token = token;
    _userId = userId;
    _email = email;

    final prefs = await SharedPreferences.getInstance();
    if (!remember) {
      await prefs.remove(_tokenKey);
      await prefs.remove(_userIdKey);
      await prefs.remove(_emailKey);
      notifyListeners();
      return;
    }
    await prefs.setString(_tokenKey, token);
    await prefs.setString(_userIdKey, userId);
    await prefs.setString(_emailKey, email);

    notifyListeners();
  }

  /// Keeps the session but swaps its token (the server issues a new one after a password change, and every token
  /// issued before it stops working).
  Future<void> replaceToken(String token) async {
    final userId = _userId, email = _email;
    if (userId == null) return;
    await _persist(token, userId, email ?? '');
  }

  /// Signs out. With [endOnServer] (a sign-out the user asked for) the token is also ended on the server, so a copy
  /// of it stops working at once (ISS-0443); best effort, never awaited, never fails the sign-out. A 401 that already
  /// ended the session passes `false`.
  Future<void> logout({bool endOnServer = true}) async {
    final token = _token;
    if (endOnServer && token != null) {
      unawaited(
        _api
            .post('/auth/logout', const <String, dynamic>{}, headers: {'Authorization': 'Bearer $token'})
            .then<void>((_) {}, onError: (Object e) => debugPrint('$_tag server sign-out failed: $e')),
      );
    }
    _token = null;
    _userId = null;
    _email = null;

    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_tokenKey);
    await prefs.remove(_userIdKey);
    await prefs.remove(_emailKey);

    debugPrint('$_tag logged out');
    notifyListeners();
  }

  /// Called by the shared `ApiClient` when a request returns 401.
  /// Clears the local session so the UI falls back to the login
  /// screen instead of showing "not authenticated" errors forever.
  void handleUnauthorized() {
    if (!isAuthenticated) return;
    debugPrint('$_tag 401 → clearing stale session');
    unawaited(logout(endOnServer: false));
  }

  // -----------------------------------------------------------------
  // Register
  // -----------------------------------------------------------------

  /// Creates an account, with the [inviteCode] the person typed (optional; sent trimmed, left out when empty).
  /// Returns null when the account is active and signed in, or a [PendingApproval] when the server created it but an
  /// administrator must approve it first: nobody is signed in then. Throws [AuthException] with words a person can
  /// act on.
  Future<PendingApproval?> register(String email, String password, {String? inviteCode}) async {
    if (_loginInFlight) {
      throw AuthException('Another login/register is in progress');
    }
    _loginInFlight = true;
    final code = normalizeInviteCode(inviteCode);

    try {
      debugPrint('$_tag register email=$email invite=${code != null}');

      final body =
          await _api.post('/auth/register', {
                'email': email,
                'password': password,
                'invite_code': ?code,
              })
              as Map<String, dynamic>;
      final pending = PendingApproval.fromRegisterBody(body);
      if (pending != null) {
        debugPrint('$_tag register ok, waiting for an administrator');
        return pending;
      }

      await _persist(body['access_token'] as String, body['user_id'] as String, body['email'] as String);
      debugPrint('$_tag register ok: user=$_userId');
      return null;
    } on UnauthorizedException catch (e) {
      throw AuthException(e.message ?? 'Registration failed');
    } on ApiException catch (e) {
      final detail = _detailFrom(e);
      if (detail == 'invalid_invite_code') throw AuthException(inviteCodeRefused);
      if (e.statusCode == 429 || detail == 'too_many_attempts') throw AuthException(registerTooManyTries);
      if (e.statusCode == 403 && code == null) throw AuthException(inviteCodeNeeded);
      // 409 duplicate email, 400 bad password, etc.
      throw AuthException(detail ?? 'HTTP ${e.statusCode}');
    } finally {
      _loginInFlight = false;
    }
  }

  /// How the server lets new accounts in (`GET /auth/registration`), or null when it cannot be read (an older
  /// server, offline): the sign-up page then shows an optional invite field and lets the server decide.
  Future<RegistrationMode?> registrationMode() async {
    try {
      final body = await _api.get('/auth/registration');
      if (body is! Map<String, dynamic>) return null;
      return RegistrationMode.fromJson(body);
    } on Exception catch (e) {
      debugPrint('$_tag registration mode unavailable: $e');
      return null;
    }
  }

  /// A wrong, used or expired invite code (the server never says which).
  static const inviteCodeRefused = 'That invite code is not valid, was already used or has expired.';

  /// Registration closed and no code typed.
  static const inviteCodeNeeded = 'Registration on this server needs an invite code.';
  static const registerTooManyTries = 'Too many sign-up attempts. Try again later.';

  /// After a sign-up the server holds for an administrator.
  static const accountCreatedPending =
      'Your account was created and is waiting for an administrator to approve it. '
      'You can sign in once it is approved.';

  /// Sign-in with the right password on an account that still waits.
  static const accountPending = 'Your account is waiting for an administrator to approve it.';

  // -----------------------------------------------------------------
  // Login
  // -----------------------------------------------------------------

  /// Signs in. [remember] false keeps the session for this run only (the quiet sign-in's "Keep me signed in").
  /// When the account has two-step verification on, nobody is signed in yet: the returned challenge goes to
  /// [completeTwoFactor] with the code (PAI-SEC-014). Null = signed in.
  Future<TwoFactorChallenge?> login(String email, String password, {bool remember = true}) async {
    if (_loginInFlight) {
      throw AuthException('Another login/register is in progress');
    }
    _loginInFlight = true;

    try {
      debugPrint('$_tag login email=$email');

      final body = await _api.post('/auth/login', {'email': email, 'password': password}) as Map<String, dynamic>;
      final challenge = TwoFactorChallenge.fromLoginBody(body);
      if (challenge != null) {
        debugPrint('$_tag login needs the two-step code');
        return challenge;
      }

      await _persist(
        body['access_token'] as String,
        body['user_id'] as String,
        body['email'] as String,
        remember: remember,
      );
      debugPrint('$_tag login ok: user=$_userId');
      return null;
    } on UnauthorizedException catch (e) {
      // Backend returns 401 for both "user not found" and "wrong password".
      // The API's own message is already generic and safe to surface.
      throw AuthException(e.message ?? 'Invalid email or password');
    } on ApiException catch (e) {
      final detail = _detailFrom(e);
      if (detail == 'account_pending') throw AuthException(accountPending);
      throw AuthException(detail ?? 'HTTP ${e.statusCode}');
    } finally {
      _loginInFlight = false;
    }
  }

  /// The second step: the code from the authenticator app (or a recovery code) for [challenge]. Throws
  /// [TwoFactorException]; its [TwoFactorException.restart] says the challenge is gone (expired, or too many wrong
  /// codes) and the person must sign in with the password again.
  Future<void> completeTwoFactor(TwoFactorChallenge challenge, String code, {bool remember = true}) async {
    try {
      final body =
          await _api.post('/auth/login/two-factor', {
                'challenge_token': challenge.token,
                'code': normalizeTwoFactorCode(code),
              })
              as Map<String, dynamic>;
      await _persist(
        body['access_token'] as String,
        body['user_id'] as String,
        body['email'] as String,
        remember: remember,
      );
      debugPrint('$_tag two-step ok: user=$_userId');
    } on UnauthorizedException catch (e) {
      final restart = e.message == 'challenge_expired';
      throw TwoFactorException(twoFactorMessage(e), restart: restart);
    } on ApiException catch (e) {
      throw TwoFactorException(twoFactorMessage(e), restart: e.statusCode == 429);
    }
  }

  // -----------------------------------------------------------------
  // Password reset with a code from the admin
  // -----------------------------------------------------------------

  /// Sets a new password with the one-time reset code an admin made for this account (`POST /auth/reset-password`;
  /// there is no e-mail: the admin hands the code over). Signs nobody in. Throws [AuthException] with words a
  /// person can act on: a wrong or used-up code, too many tries, or the server's reason a password is refused.
  Future<void> resetPassword({required String email, required String code, required String newPassword}) async {
    try {
      await _api.post('/auth/reset-password', {'email': email, 'code': code, 'new_password': newPassword});
    } on UnauthorizedException catch (e) {
      throw AuthException(e.message ?? resetCodeRefused);
    } on ApiException catch (e) {
      final detail = _detailFrom(e);
      if (e.statusCode == 429 || detail == 'too_many_attempts') throw AuthException(resetTooManyTries);
      if (detail == 'invalid_or_expired_code' || (e.statusCode == 400 && detail == null))
        throw AuthException(resetCodeRefused);
      if (e.statusCode == 404) throw AuthException(resetUnsupported);
      // A refused password (422): FastAPI's validation list, whose first message _detailFrom reads; the code still works.
      if (e.statusCode == 422) {
        final words = detail != null && !detail.startsWith('[') && !detail.startsWith('{') ? detail : null;
        throw AuthException(words ?? resetWeakPassword);
      }
      throw AuthException(detail ?? 'The password could not be changed (HTTP ${e.statusCode}).');
    }
  }

  /// What the reset screen says for a wrong, used or expired code (the server never says which).
  static const resetCodeRefused = 'That code is wrong or has expired. Ask your admin for a new one.';

  /// After too many wrong tries the server voids the code, so only a new one helps.
  static const resetTooManyTries = 'Too many tries. Ask your admin for a new code.';
  static const resetWeakPassword = 'Choose a stronger password.';
  static const resetUnsupported = 'This PAI server cannot reset passwords yet. Ask your admin to update it.';

  // -----------------------------------------------------------------
  // Error helpers
  // -----------------------------------------------------------------

  String? _detailFrom(ApiException e) {
    final body = e.body;
    if (body is! Map || body['detail'] == null) return null;
    final detail = body['detail'];
    // FastAPI's validation errors are a list of {loc, msg}: show the first message, not the raw list.
    if (detail is List && detail.isNotEmpty) {
      final first = detail.first;
      if (first is Map && first['msg'] != null) return first['msg'].toString();
    }
    return detail.toString();
  }
}

/// A refused two-step code. [restart] = go back to the password step.
class TwoFactorException extends AuthException {
  TwoFactorException(super.message, {this.restart = false});
  final bool restart;
}

class AuthException implements Exception {
  final String message;
  AuthException(this.message);
  @override
  String toString() => message;
}
