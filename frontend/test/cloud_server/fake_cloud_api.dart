import 'package:pai_mobile/core/api/api_client.dart';

Map<String, dynamic> serverJson({
  String status = 'running',
  bool online = true,
  String name = 'Heavy jobs',
  int idle = 30,
  String? error,
  String? reason,
  String id = 'srv1',
  String device = 'dev-cloud',
  double used = 0,
  double? limit,
}) => {
  'id': id,
  'name': name,
  'status': status,
  'status_reason': reason,
  'error': error,
  'device_id': device,
  'provider': 'docker',
  'preset': 'medium',
  'resources': {'cpus': 2, 'memory_mb': 4096, 'disk_gb': 20, 'pids': 512},
  'idle_timeout_minutes': idle,
  'device_online': online,
  'last_active_at': '2026-12-08T10:00:00+00:00',
  'started_at': null,
  'stopped_at': null,
  'created_at': '2026-12-08T09:00:00+00:00',
  'usage': {'used_hours': used, 'limit_hours': limit, 'exceeded': limit != null && used >= limit},
};

const optionsJson = {
  'enabled': true,
  'default_preset': 'medium',
  'presets': {
    'small': {'cpus': 1, 'memory_mb': 2048, 'disk_gb': 10, 'pids': 512},
    'medium': {'cpus': 2, 'memory_mb': 4096, 'disk_gb': 20, 'pids': 512},
    'large': {'cpus': 4, 'memory_mb': 8192, 'disk_gb': 40, 'pids': 512},
  },
  'idle_timeout': {'default': 30, 'min': 5, 'max': 1440},
  'defaults': {
    'allow_remote_install': true,
    'allow_remote_invoke': true,
    'allow_terminal': false,
    'allow_log_streaming': false,
  },
};

/// A scripted backend for `/servers/*` and the server device's switch routes; records every call.
class FakeCloudApi extends ApiClient {
  FakeCloudApi({this.enabled = true, this.server}) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  bool enabled;
  Map<String, dynamic>? server;
  final calls = <String>[];
  final bodies = <String, Map<String, dynamic>>{};
  ApiException? failNext;
  int refreshes = 0;
  Map<String, bool> device = {'install': true, 'invoke': true, 'terminal': false, 'logs': false};

  void _maybeFail() {
    final f = failNext;
    if (f != null) {
      failNext = null;
      throw f;
    }
  }

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    calls.add('GET $path');
    if (path == '/servers/me') {
      refreshes++;
      _maybeFail();
      return enabled ? {'enabled': true, 'server': server} : {'enabled': false, 'server': null};
    }
    if (path == '/servers/options') return enabled ? optionsJson : {'enabled': false};
    if (path == '/servers/me/logs') {
      _maybeFail();
      return {'logs': 'hello from the server'};
    }
    if (path.endsWith('/remote-access')) {
      return {'allow_remote_install': device['install'], 'allow_remote_invoke': device['invoke']};
    }
    if (path.endsWith('/terminal-access')) return {'allow_terminal': device['terminal']};
    if (path.endsWith('/log-streaming')) return {'allow_log_streaming': device['logs']};
    throw StateError('unexpected GET $path');
  }

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    calls.add('POST $path');
    bodies['POST $path'] = body;
    _maybeFail();
    if (path == '/servers') {
      return {'server': server = serverJson(status: 'creating', online: false, name: body['name'] as String)};
    }
    if (path == '/servers/me/start') return {'server': server = serverJson(status: 'starting', online: false)};
    if (path == '/servers/me/stop') return {'server': server = serverJson(status: 'stopping')};
    throw StateError('unexpected POST $path');
  }

  @override
  Future<dynamic> put(String path, Map<String, dynamic> body) async {
    calls.add('PUT $path');
    bodies['PUT $path'] = body;
    _maybeFail();
    return {};
  }

  @override
  Future<dynamic> patch(String path, Map<String, dynamic> body) async {
    calls.add('PATCH $path');
    bodies['PATCH $path'] = body;
    _maybeFail();
    return {
      'server': server = {...?server, ...body},
    };
  }

  @override
  Future<dynamic> delete(String path) async {
    calls.add('DELETE $path');
    _maybeFail();
    return {'removing': true};
  }
}
