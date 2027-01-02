// lib/documents/uploads_api.dart
//
// Files the user uploaded to the backend for document search (`/documents/uploads`): list, upload, start /
// stop / cancel indexing, take out of the index, delete, download a copy.
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/api/api_client.dart';

class UploadedDoc {
  const UploadedDoc({
    required this.id,
    required this.filename,
    required this.size,
    required this.status,
    this.error,
    this.chunks = 0,
    this.chunksTotal = 0,
    this.percent,
    this.madeByPai = false,
  });

  final String id;
  final String filename;
  final int size;

  /// uploaded | queued | indexing | indexed | stopped | failed
  final String status;
  final String? error;
  final int chunks;
  final int chunksTotal;
  final double? percent;

  /// PAI made it for the user (a report, a picture); they did not upload it.
  final bool madeByPai;

  bool get active => status == 'queued' || status == 'indexing';
  bool get hasIndex => status == 'indexed' || status == 'stopped';
  bool get canStart => status == 'uploaded' || status == 'stopped' || status == 'failed';

  factory UploadedDoc.fromJson(Map<String, dynamic> j) => UploadedDoc(
    id: j['id'].toString(),
    filename: j['filename']?.toString() ?? 'file',
    size: (j['size'] as num?)?.toInt() ?? 0,
    status: j['status']?.toString() ?? 'uploaded',
    error: j['error']?.toString(),
    chunks: (j['chunks'] as num?)?.toInt() ?? 0,
    chunksTotal: (j['chunks_total'] as num?)?.toInt() ?? 0,
    percent: (j['percent'] as num?)?.toDouble(),
    madeByPai: j['made_by_pai'] == true,
  );
}

/// What the Documents screen needs from the backend (a fake in tests).
abstract class DocumentUploadsApi {
  Future<List<UploadedDoc>> list();
  Future<UploadedDoc> upload(String filename, List<int> bytes);
  Future<UploadedDoc> start(String id);
  Future<UploadedDoc> stop(String id);
  Future<UploadedDoc> cancel(String id);
  Future<UploadedDoc> unindex(String id);
  Future<void> delete(String id);

  /// The file's bytes as uploaded (`GET /documents/uploads/{id}/download`, owner only).
  Future<List<int>> download(String id);
}

class HttpDocumentUploadsApi implements DocumentUploadsApi {
  HttpDocumentUploadsApi(this.api);
  final ApiClient api;

  static Map<String, dynamic> _map(dynamic v) => v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};

  @override
  Future<List<UploadedDoc>> list() async {
    final raw = _map(await api.get('/documents/uploads'));
    final files = raw['files'];
    return files is List
        ? [
            for (final f in files)
              if (f is Map) UploadedDoc.fromJson(Map<String, dynamic>.from(f)),
          ]
        : const [];
  }

  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) async {
    final req = http.Request('POST', api.urlFor('/documents/uploads').replace(queryParameters: {'filename': filename}))
      ..bodyBytes = bytes;
    final r = await api.send(req); // adds the token and this device's id
    if (r.statusCode == 401) {
      api.auth?.handleUnauthorized();
      throw UnauthorizedException();
    }
    dynamic body;
    try {
      body = jsonDecode(utf8.decode(r.bodyBytes, allowMalformed: true));
    } catch (_) {}
    if (r.statusCode < 200 || r.statusCode >= 300) throw ApiException(r.statusCode, body);
    return UploadedDoc.fromJson(_map(body));
  }

  Future<UploadedDoc> _act(String id, String action) async =>
      UploadedDoc.fromJson(_map(await api.post('/documents/uploads/$id/$action', {})));

  @override
  Future<UploadedDoc> start(String id) => _act(id, 'index');
  @override
  Future<UploadedDoc> stop(String id) => _act(id, 'stop');
  @override
  Future<UploadedDoc> cancel(String id) => _act(id, 'cancel');
  @override
  Future<UploadedDoc> unindex(String id) => _act(id, 'unindex');

  @override
  Future<void> delete(String id) async {
    await api.delete('/documents/uploads/$id');
  }

  @override
  Future<List<int>> download(String id) async {
    final r = await api.send(http.Request('GET', api.urlFor('/documents/uploads/$id/download')));
    if (r.statusCode == 401) {
      api.auth?.handleUnauthorized();
      throw UnauthorizedException();
    }
    if (r.statusCode < 200 || r.statusCode >= 300) {
      dynamic body;
      try {
        body = jsonDecode(utf8.decode(r.bodyBytes, allowMalformed: true));
      } catch (_) {}
      throw ApiException(r.statusCode, body);
    }
    return r.bodyBytes;
  }
}
