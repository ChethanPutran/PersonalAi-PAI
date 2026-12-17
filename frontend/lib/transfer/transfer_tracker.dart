// lib/transfer/transfer_tracker.dart
//
// What the user sees of their file transfers: the live `transfer.progress` frames the backend pushes to every
// connected device (no polling), plus `GET /transfers` once on open and as a fallback while something is active.
import 'dart:async';

import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';

const kActiveTransferStatuses = {'requested', 'uploading', 'ready', 'downloading', 'paused'};

String formatBytes(num n) {
  const units = ['B', 'KB', 'MB', 'GB'];
  var v = n.toDouble();
  var i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return i == 0 ? '${v.toStringAsFixed(0)} B' : '${v.toStringAsFixed(1)} ${units[i]}';
}

String formatDuration(num seconds) {
  final s = seconds.round().clamp(0, 1 << 31);
  if (s < 90) return '$s s';
  if (s < 600) return '${s ~/ 60} min ${(s % 60).toString().padLeft(2, '0')} s';
  if (s < 5400) return '${s ~/ 60} min';
  return '${s ~/ 3600} h ${(s % 3600) ~/ 60} min';
}

class TransferTracker extends ChangeNotifier {
  TransferTracker({required this.api});
  final ApiClient api;

  final Map<String, Map<String, dynamic>> _byId = {};

  /// Newest first.
  List<Map<String, dynamic>> get transfers =>
      _byId.values.toList()
        ..sort((a, b) => (b['created_at']?.toString() ?? '').compareTo(a['created_at']?.toString() ?? ''));

  bool get anyActive => _byId.values.any((t) => kActiveTransferStatuses.contains(t['status']));
  int get activeCount => _byId.values.where((t) => kActiveTransferStatuses.contains(t['status'])).length;

  /// One `transfer.progress` frame's `transfer` view.
  void apply(Object? view) {
    if (view is! Map || view['id'] == null) return;
    _byId[view['id'].toString()] = Map<String, dynamic>.from(view);
    notifyListeners();
  }

  Future<void> refresh() async {
    try {
      final raw = await api.get('/transfers');
      final list = raw is Map && raw['transfers'] is List ? raw['transfers'] as List : const [];
      for (final t in list) {
        if (t is Map && t['id'] != null) _byId[t['id'].toString()] = Map<String, dynamic>.from(t);
      }
      notifyListeners();
    } catch (e) {
      debugPrint('[TransferTracker] refresh failed: $e');
    }
  }

  Future<void> cancel(String id) async {
    await api.post('/transfers/$id/cancel', {});
    await refresh();
  }

  /// Stop moving bytes; what arrived is kept (`POST /transfers/{id}/pause`).
  Future<void> pause(String id) async {
    apply(await api.post('/transfers/$id/pause', {}));
  }

  /// Continue a paused transfer from where it stopped (`POST /transfers/{id}/resume`).
  Future<void> resume(String id) async {
    apply(await api.post('/transfers/$id/resume', {}));
  }

  void clear() {
    _byId.clear();
    notifyListeners();
  }
}
