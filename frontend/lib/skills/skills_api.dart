import '../core/api/api_client.dart';
import 'skill.dart';

/// Skills are switched off on this server (`skills.enabled`).
class SkillsDisabledException implements Exception {
  const SkillsDisabledException();
}

/// What the Skills screen needs from the backend (a fake in tests). Starting a skill is not here: it is a chat message
/// ([Skill.runMessage]), so approvals, history and Stop are the chat's own.
abstract class SkillsApi {
  /// The user's own skills, then the built-in ones. Throws [SkillsDisabledException] when the server has them off.
  Future<List<Skill>> list();

  /// The newest runs of one skill.
  Future<List<SkillRun>> runs(String skillId);
  Future<void> setEnabled(String skillId, {required bool enabled});
  Future<void> delete(String skillId);
}

class HttpSkillsApi implements SkillsApi {
  HttpSkillsApi(this.api);
  final ApiClient api;

  static const int _runsShown = 10;

  @override
  Future<List<Skill>> list() async {
    try {
      final raw = await api.get('/skills');
      final rows = raw is Map && raw['skills'] is List ? raw['skills'] as List : const <Object?>[];
      return [for (final r in rows) ?Skill.tryParse(r)];
    } on ApiException catch (e) {
      final body = e.body, detail = body is Map ? body['detail'] : null;
      if (e.statusCode == 403 && detail is Map && detail['code'] == 'skills_disabled') {
        throw const SkillsDisabledException();
      }
      rethrow;
    }
  }

  @override
  Future<List<SkillRun>> runs(String skillId) async {
    final query = Uri(queryParameters: {'skill_id': skillId, 'limit': '$_runsShown'}).query;
    final raw = await api.get('/skills/runs?$query');
    final rows = raw is Map && raw['runs'] is List ? raw['runs'] as List : const <Object?>[];
    return [for (final r in rows) ?SkillRun.tryParse(r)];
  }

  @override
  Future<void> setEnabled(String skillId, {required bool enabled}) async {
    await api.put('/skills/${Uri.encodeComponent(skillId)}/enabled', {'enabled': enabled});
  }

  @override
  Future<void> delete(String skillId) async {
    await api.delete('/skills/${Uri.encodeComponent(skillId)}');
  }
}
