// lib/transfer/transfer_api.dart
//
// The backend's /transfers API as this device uses it (the device side of `pai.transfer`).
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../core/api/api_client.dart';

/// What the transfer handler needs from the backend (a fake in tests).
abstract class TransferApi {
  Future<Map<String, dynamic>> get(String tid);
  Future<Map<String, dynamic>> begin(String tid, int size, String sha256, String filename);
  Future<int> putChunk(String tid, int offset, List<int> data);
  Future<void> finish(String tid);
  Future<void> complete(String tid, String? savedAs);
  Future<void> fail(String tid, String reason);

  /// The file from [offset] on (a Range request).
  Stream<List<int>> download(String tid, {int offset = 0});
}

class HttpTransferApi implements TransferApi {
  HttpTransferApi(this.api);
  final ApiClient api;

  static Map<String, dynamic> _map(dynamic v) => v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};

  @override
  Future<Map<String, dynamic>> get(String tid) async => _map(await api.get('/transfers/$tid'));

  @override
  Future<Map<String, dynamic>> begin(String tid, int size, String sha256, String filename) async =>
      _map(await api.post('/transfers/$tid/begin', {'size': size, 'sha256': sha256, 'filename': filename}));

  @override
  Future<int> putChunk(String tid, int offset, List<int> data) async {
    final req = http.Request('PUT', api.urlFor('/transfers/$tid/chunk').replace(queryParameters: {'offset': '$offset'}))
      ..bodyBytes = data;
    final r = await api.send(req);                       // adds the token and this device's id
    if (r.statusCode == 401) {
      api.auth?.handleUnauthorized();
      throw UnauthorizedException();
    }
    if (r.statusCode < 200 || r.statusCode >= 300) {
      throw ApiException(r.statusCode, _tryJson(r.bodyBytes));
    }
    final body = _tryJson(r.bodyBytes);
    return body is Map && body['received'] is int ? body['received'] as int : offset + data.length;
  }

  @override
  Future<void> finish(String tid) async => api.post('/transfers/$tid/finish', {});

  @override
  Future<void> complete(String tid, String? savedAs) async => api.post('/transfers/$tid/complete', {'saved_as': savedAs});

  @override
  Future<void> fail(String tid, String reason) async {
    try {
      await api.post('/transfers/$tid/fail', {'reason': reason.length > 300 ? reason.substring(0, 300) : reason});
    } catch (e) {
      debugPrint('[Transfer] could not report failure of $tid: $e');   // the backend also expires a quiet transfer
    }
  }

  @override
  Stream<List<int>> download(String tid, {int offset = 0}) async* {
    final client = http.Client();
    try {
      final req = http.Request('GET', api.urlFor('/transfers/$tid/download'))
        ..headers.addAll(api.authHeaders)
        ..headers.remove('Content-Type');
      if (offset > 0) req.headers['Range'] = 'bytes=$offset-';
      final resp = await client.send(req);
      if (resp.statusCode == 401) {
        api.auth?.handleUnauthorized();
        throw UnauthorizedException();
      }
      if (resp.statusCode < 200 || resp.statusCode >= 300) {
        throw ApiException(resp.statusCode, _tryJson(await resp.stream.toBytes()));
      }
      yield* resp.stream;
    } finally {
      client.close();
    }
  }

  static dynamic _tryJson(List<int> bytes) {
    try {
      return jsonDecode(utf8.decode(bytes, allowMalformed: true));
    } catch (_) {
      return null;
    }
  }
}
