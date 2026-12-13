/// App-update orchestration for Android: settings, signed-manifest check, selection, verified download, install.
///
/// Trust model (see README.md): the backend relay and GitHub are only transport. A manifest is accepted only when
/// its Ed25519 signature verifies against a key compiled into this app (`trusted_keys.dart`); an artifact only when
/// its size and sha256 equal the SIGNED values. Nothing is handed to the installer before both checks passed.
///
/// What runs in the background is limited to what Dart can do while the process is alive: a check at start, on
/// resume (if the last one is older than ~6 h) and on a periodic timer. There is NO app-closed background work.
library;

import 'dart:async';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter/widgets.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../core/api/api_client.dart';
import '../core/app_version.dart' show kAppVersion;
import '../notifications/notification_service.dart';
import 'trusted_keys.dart';
import 'update_download.dart';
import 'update_errors.dart';
import 'update_installer.dart';
import 'update_policy.dart';
import 'update_verifier.dart';
import 'update_version.dart';

/// Where the signed manifests are published when the PAI backend cannot supply them.
const String kManifestFallbackBase =
    'https://github.com/ChethanPutran/PersonalAi-PAI/releases/download/update-manifests';

const Duration kCheckInterval = Duration(hours: 6);
const int kUpdateNotificationId = 7301;

/// Failure codes from native after which retrying the same version is pointless.
const Set<String> kDefinitiveInstallFailures = {
  'signature_mismatch',
  'version_mismatch',
  'integrity',
  'invalid',
  'incompatible',
};

enum UpdatePhase { idle, checking, upToDate, available, downloading, ready, installing, awaitingUser, error }

/// A plain-language message for an [UpdateException].
String describeUpdateError(UpdateException e) {
  switch (e.code) {
    case UpdateException.noTrustedKeys:
      return 'This build has no update signing key, so updates are switched off. Nothing was downloaded.';
    case UpdateException.badSignature:
      return 'The update information is not signed by a key this app trusts. It was ignored.';
    case UpdateException.manifestExpired:
      return 'The update information has expired (the publisher stopped refreshing it). It was ignored.';
    case UpdateException.manifestReplay:
      return 'The update information is older than one already seen. It was ignored.';
    case UpdateException.integrityFailed:
      return 'The downloaded file does not match what was signed. It was deleted.';
    default:
      return e.message;
  }
}

String _plainRejection(UpdateRejection r) {
  switch (r.code) {
    case 'rollout':
      return 'Version ${r.version} is rolling out in stages and has not reached this device yet.';
    case 'requires_unknown':
    case 'requires_unsatisfied':
      return 'Version ${r.version} cannot be offered yet: ${r.reason}.';
    case 'version_code_not_higher':
      return 'Version ${r.version} would not be an upgrade for Android (${r.reason}).';
    case 'no_artifact':
      return 'Version ${r.version} has no download for this device (${r.reason}).';
    default:
      return 'Version ${r.version} was skipped: ${r.reason}.';
  }
}

class UpdateService extends ChangeNotifier with WidgetsBindingObserver {
  UpdateService({UpdateInstallerChannel? installer, UpdateHttp? downloader, TrustStore? trust})
    : _installerOverride = installer,
      _httpOverride = downloader,
      _trust = trust;

  /// The one instance the app uses (created on first use).
  static final UpdateService instance = UpdateService();

  /// Updates are an Android feature (PackageInstaller). Elsewhere the screen explains that.
  static bool get supported => Platform.isAndroid;

  final UpdateInstallerChannel? _installerOverride;
  final UpdateHttp? _httpOverride;
  late final UpdateInstallerChannel installer = _installerOverride ?? UpdateInstallerChannel();
  late final UpdateHttp _http = _httpOverride ?? UpdateHttp();
  TrustStore? _trust;

  ApiClient? _api;
  SharedPreferences? _prefs;
  Timer? _timer;
  StreamSubscription<InstallResult>? _installSub;
  bool _started = false;
  bool _busy = false;
  bool _disposed = false;

  // ---- settings (persisted) --------------------------------------------------------------------------------
  ReleaseChannel channel = ReleaseChannel.stable;
  bool autoCheck = true;
  bool wifiOnly = true;
  bool autoInstall = true;
  DateTime? lastCheck;

  // ---- state (for the screen) -----------------------------------------------------------------------------
  UpdatePhase phase = UpdatePhase.idle;
  String installedVersion = kAppVersion;
  int installedVersionCode = 0;
  UpdateCandidate? candidate;
  File? readyFile;
  double progress = 0;
  String? lastError;
  String? note; // non-error remark: "waiting for Wi-Fi", "confirm on the screen Android shows", ...
  List<String> skipped = const [];
  bool canInstall = true;

  bool get busy => _busy;
  bool get hasTrustedKey => kTrustedUpdateKeys.isNotEmpty;

  // ---- lifecycle ---------------------------------------------------------------------------------------------

  /// Supplies the authenticated client for the backend relay (call again whenever the client is rebuilt) and, the
  /// first time, starts the background behaviour. Safe to call repeatedly.
  void start({ApiClient? api}) {
    if (api != null) _api = api;
    if (!supported || _started) return;
    _started = true;
    WidgetsBinding.instance.addObserver(this);
    _installSub = installer.results.listen(_onInstallResult);
    _timer = Timer.periodic(kCheckInterval, (_) {
      if (autoCheck) unawaited(checkNow(background: true));
    });
    unawaited(_init());
  }

  void attachApi(ApiClient? api) => _api = api;

  Future<void> _init() async {
    await _loadSettings();
    await _refreshInstalled();
    _notify();
    if (autoCheck) await checkNow(background: true);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (!supported) return;
    if (state == AppLifecycleState.resumed) {
      unawaited(_onResumed());
    } else if (state == AppLifecycleState.paused || state == AppLifecycleState.hidden) {
      // The app is idle (nobody is looking at it): a good moment to install a downloaded update.
      if (phase == UpdatePhase.ready && autoInstall) unawaited(installNow(auto: true));
    }
  }

  Future<void> _onResumed() async {
    try {
      canInstall = await installer.canRequestInstalls();
      _notify();
    } catch (_) {}
    final last = lastCheck;
    final stale = last == null || DateTime.now().difference(last) > kCheckInterval;
    if (autoCheck && stale) await checkNow(background: true);
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    _installSub?.cancel();
    if (_started) WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  // ---- settings ------------------------------------------------------------------------------------------------

  Future<SharedPreferences> _p() async => _prefs ??= await SharedPreferences.getInstance();

  Future<void> _loadSettings() async {
    try {
      final p = await _p();
      channel = ReleaseChannel.parse(p.getString('update.channel')) ?? ReleaseChannel.stable;
      autoCheck = p.getBool('update.auto_check') ?? true;
      wifiOnly = p.getBool('update.wifi_only') ?? true;
      autoInstall = p.getBool('update.auto_install') ?? true;
      final ms = p.getInt('update.last_check');
      lastCheck = ms == null ? null : DateTime.fromMillisecondsSinceEpoch(ms);
    } catch (_) {
      /* defaults */
    }
  }

  Future<void> loadSettings() async {
    await _loadSettings();
    await _refreshInstalled();
    _notify();
  }

  Future<void> setChannel(ReleaseChannel c) async {
    if (c == channel) return;
    channel = c;
    candidate = null;
    readyFile = null;
    skipped = const [];
    phase = UpdatePhase.idle;
    lastError = null;
    note = null;
    _notify();
    try {
      await (await _p()).setString('update.channel', c.wire);
    } catch (_) {}
    unawaited(checkNow());
  }

  Future<void> setAutoCheck(bool v) async {
    autoCheck = v;
    _notify();
    try {
      await (await _p()).setBool('update.auto_check', v);
    } catch (_) {}
  }

  Future<void> setWifiOnly(bool v) async {
    wifiOnly = v;
    _notify();
    try {
      await (await _p()).setBool('update.wifi_only', v);
    } catch (_) {}
  }

  Future<void> setAutoInstall(bool v) async {
    autoInstall = v;
    _notify();
    try {
      await (await _p()).setBool('update.auto_install', v);
    } catch (_) {}
  }

  Future<Set<String>> _badVersions() async {
    try {
      return ((await _p()).getStringList('update.bad') ?? const <String>[]).toSet();
    } catch (_) {
      return <String>{};
    }
  }

  Future<void> _markBad(String version) async {
    try {
      final p = await _p();
      final bad = (p.getStringList('update.bad') ?? <String>[]).toSet()..add(version);
      await p.setStringList('update.bad', bad.toList());
    } catch (_) {}
  }

  /// Forget every version marked as failed (so it can be offered again).
  Future<void> clearKnownBad() async {
    try {
      await (await _p()).remove('update.bad');
    } catch (_) {}
    unawaited(checkNow());
  }

  /// A random id, stable for this install, used only to place the device in staged-rollout buckets.
  Future<String> _deviceId() async {
    final p = await _p();
    var id = p.getString('update.device_id');
    if (id == null || id.isEmpty) {
      final rng = Random.secure();
      id = [for (var i = 0; i < 16; i++) rng.nextInt(256).toRadixString(16).padLeft(2, '0')].join();
      await p.setString('update.device_id', id);
    }
    return id;
  }

  Future<void> _refreshInstalled() async {
    if (!supported) return;
    try {
      installedVersionCode = await installer.installedVersionCode();
      installedVersion = (await installer.installedVersionName()) ?? kAppVersion;
      canInstall = await installer.canRequestInstalls();
    } catch (_) {
      installedVersion = kAppVersion;
    }
  }

  // ---- check -------------------------------------------------------------------------------------------------

  TrustStore _requireTrust() {
    final t = _trust ??= TrustStore(kTrustedUpdateKeys);
    return t;
  }

  Future<Uint8List> _fetchManifestBytes(ReleaseChannel ch) async {
    final api = _api;
    if (api != null) {
      try {
        final uri = api.urlFor('/updates/manifest').replace(queryParameters: {'channel': ch.wire});
        final resp = await api.send(http.Request('GET', uri)).timeout(const Duration(seconds: 20));
        if (resp.statusCode == 200 && resp.bodyBytes.isNotEmpty) return resp.bodyBytes;
      } catch (_) {
        /* no backend, 404, offline: fall back to the public copy */
      }
    }
    final bytes = await _http.fetchBytes('$kManifestFallbackBase/${ch.wire}.json');
    if (bytes == null) {
      throw UpdateException(UpdateException.badManifest, 'No ${ch.wire} update manifest has been published yet.');
    }
    return bytes;
  }

  /// Versions of other components, for a release's `requires`. Unknown stays unknown (and blocks).
  Future<Map<String, String?>> _knownVersions() async {
    final api = _api;
    if (api == null) return const {};
    try {
      final d = await api.get('/system/health');
      if (d is Map && d['version'] is String) return {'backend': d['version'] as String};
    } catch (_) {}
    return const {};
  }

  /// Fetches, verifies and evaluates the manifest of the followed channel. [background] checks are quiet: they
  /// download automatically (respecting Wi-Fi-only) and never open settings screens.
  Future<void> checkNow({bool background = false}) async {
    if (!supported || _busy) return;
    _busy = true;
    phase = UpdatePhase.checking;
    lastError = null;
    note = null;
    skipped = const [];
    _notify();
    final ch = channel;
    try {
      await _refreshInstalled();
      final raw = await _fetchManifestBytes(ch);
      final p = await _p();
      final seqKey = 'update.seq.${ch.wire}';
      final last = p.getInt(seqKey) ?? 0;
      final manifest = verifyManifest(
        raw,
        _requireTrust(),
        expectedChannel: ch,
        now: DateTime.now().toUtc(),
        lastSequence: last,
      );
      if (manifest.sequence > last) await p.setInt(seqKey, manifest.sequence);

      final bad = await _badVersions();
      final sel = selectUpdate(
        manifest: manifest,
        channel: ch,
        installedVersion: installedVersion,
        installedVersionCode: installedVersionCode,
        arch: await installer.abi(),
        deviceId: await _deviceId(),
        known: await _knownVersions(),
        isBad: bad.contains,
      );
      skipped = [for (final r in sel.rejections) _plainRejection(r)];
      candidate = sel.candidate;
      readyFile = null;
      progress = 0;
      phase = candidate == null ? UpdatePhase.upToDate : UpdatePhase.available;
    } on UpdateException catch (e) {
      candidate = null;
      lastError = describeUpdateError(e);
      phase = UpdatePhase.error;
    } on ArgumentError catch (e) {
      candidate = null;
      lastError = 'The built-in update key list is invalid: ${e.message}';
      phase = UpdatePhase.error;
    } catch (e) {
      candidate = null;
      lastError = 'Could not check for updates: $e';
      phase = UpdatePhase.error;
    } finally {
      lastCheck = DateTime.now();
      try {
        await (await _p()).setInt('update.last_check', lastCheck!.millisecondsSinceEpoch);
      } catch (_) {}
      _busy = false;
      _notify();
    }
    if (candidate != null && background) await download();
  }

  // ---- download ----------------------------------------------------------------------------------------------

  Future<File> _fileFor(UpdateCandidate c) async {
    final dir = Directory('${(await getApplicationSupportDirectory()).path}/updates');
    await dir.create(recursive: true);
    final safe = c.version.replaceAll(RegExp(r'[^A-Za-z0-9._-]'), '_');
    return File('${dir.path}/pai-$safe-${c.artifact.sha256.substring(0, 12)}.apk');
  }

  Future<void> _cleanupOthers(File keep) async {
    try {
      await for (final e in keep.parent.list()) {
        if (e is File && e.path != keep.path) {
          try {
            await e.delete();
          } catch (_) {}
        }
      }
    } catch (_) {}
  }

  /// Downloads and verifies the candidate. Without [userInitiated], Wi-Fi-only is respected.
  Future<void> download({bool userInitiated = false}) async {
    final c = candidate;
    if (!supported || c == null || _busy) return;
    if (!userInitiated && wifiOnly) {
      bool metered = true;
      try {
        metered = await installer.isMetered();
      } catch (_) {}
      if (metered) {
        note = 'Update ${c.version} found. It will download on an unmetered network (Wi-Fi only is on).';
        _notify();
        return;
      }
    }
    _busy = true;
    phase = UpdatePhase.downloading;
    progress = 0;
    lastError = null;
    note = null;
    _notify();
    try {
      final dest = await _fileFor(c);
      var have = false;
      if (await dest.exists()) {
        try {
          await verifyFileIntegrity(dest, sha256: c.artifact.sha256, size: c.artifact.size);
          have = true;
        } on UpdateException {
          await dest.delete();
        }
      }
      if (!have) {
        await _http.downloadFile(
          url: c.artifact.url,
          dest: dest,
          size: c.artifact.size,
          sha256: c.artifact.sha256,
          onProgress: (got, total) {
            final p = total <= 0 ? 0.0 : got / total;
            if (p - progress >= 0.01 || got == total) {
              progress = p;
              _notify();
            }
          },
        );
      }
      readyFile = dest;
      progress = 1;
      phase = UpdatePhase.ready;
      unawaited(_cleanupOthers(dest));
    } on UpdateException catch (e) {
      lastError = describeUpdateError(e);
      phase = UpdatePhase.error;
    } catch (e) {
      lastError = 'Download failed: $e';
      phase = UpdatePhase.error;
    } finally {
      _busy = false;
      _notify();
    }
    if (phase == UpdatePhase.ready) await _announceReady(c);
  }

  Future<void> _announceReady(UpdateCandidate c) async {
    final state = WidgetsBinding.instance.lifecycleState;
    final inBackground =
        state == AppLifecycleState.paused || state == AppLifecycleState.hidden || state == AppLifecycleState.detached;
    if (autoInstall && inBackground) {
      await installNow(auto: true);
      if (phase != UpdatePhase.ready) return; // installing / waiting for the user: that is the notice
    }
    try {
      final p = await _p();
      if (p.getString('update.notified') == c.version) return;
      await p.setString('update.notified', c.version);
      await NotificationService.show(
        title: 'Update ready to install',
        body: 'PAI ${c.version} is downloaded and verified. Open PAI > Profile > App updates to install it.',
        id: kUpdateNotificationId,
      );
    } catch (_) {}
  }

  // ---- install -----------------------------------------------------------------------------------------------

  /// Hands the verified APK to Android. The file is checked once more right before; native re-hashes it again.
  /// Android may still ask the user to confirm: that is [UpdatePhase.awaitingUser].
  Future<void> installNow({bool auto = false}) async {
    final c = candidate;
    final f = readyFile;
    if (!supported || c == null || f == null) return;
    if (phase == UpdatePhase.installing || _busy) return;
    _busy = true;
    try {
      try {
        if (!await f.exists()) {
          throw const UpdateException(UpdateException.integrityFailed, 'the downloaded file is gone');
        }
        await verifyFileIntegrity(f, sha256: c.artifact.sha256, size: c.artifact.size);
      } on UpdateException catch (e) {
        try {
          if (await f.exists()) await f.delete();
        } catch (_) {}
        readyFile = null;
        lastError = describeUpdateError(e);
        phase = UpdatePhase.error;
        _notify();
        return;
      }
      canInstall = await installer.canRequestInstalls();
      if (!canInstall) {
        phase = UpdatePhase.ready;
        lastError = 'Allow PAI to install apps in Android settings, then tap Install again.';
        _notify();
        if (!auto) await installer.openInstallSettings();
        return;
      }
      phase = UpdatePhase.installing;
      lastError = null;
      note = null;
      _notify();
      final r = await installer.installApk(
        path: f.path,
        sha256: c.artifact.sha256,
        size: c.artifact.size,
        versionCode: c.artifact.versionCode ?? 0,
      );
      _onInstallResult(r);
    } catch (e) {
      phase = UpdatePhase.error;
      lastError = 'Install failed: $e';
      _notify();
    } finally {
      _busy = false;
    }
  }

  void _onInstallResult(InstallResult r) {
    switch (r.status) {
      case InstallStatus.success:
        phase = UpdatePhase.upToDate;
        note = 'Update installed.';
        lastError = null;
      case InstallStatus.pendingUserAction:
        phase = UpdatePhase.awaitingUser;
        note = 'Android needs you to confirm the update on its own screen.';
      case InstallStatus.failure:
        final code = r.code;
        if (code == 'aborted') {
          phase = UpdatePhase.ready;
          note = 'Install cancelled. You can try again.';
        } else {
          phase = UpdatePhase.error;
          lastError = r.message.isEmpty ? 'The install failed.' : r.message;
          final cand = candidate;
          if (code != null && kDefinitiveInstallFailures.contains(code) && cand != null) {
            unawaited(_markBad(cand.version));
            final f = readyFile;
            readyFile = null;
            if (f != null) unawaited(f.delete().then<void>((_) {}, onError: (_) {}));
          }
        }
    }
    _notify();
  }

  /// Re-opens Android's confirmation screen for an install that is waiting for the user.
  Future<void> confirmPendingInstall() async {
    try {
      final shown = await installer.launchPendingInstall();
      if (!shown) {
        note = 'Nothing is waiting for confirmation. Tap Install again.';
        phase = UpdatePhase.ready;
        _notify();
      }
    } catch (_) {}
  }
}
