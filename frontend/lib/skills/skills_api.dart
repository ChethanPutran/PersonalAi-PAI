import '../core/api/api_client.dart';
import 'skill.dart';
import 'skill_draft.dart';

/// Skills are switched off on this server (`skills.enabled`).
class SkillsDisabledException implements Exception {
  const SkillsDisabledException();
}

/// The server refused a draft, in words for the user.
class SkillRefusedException implements Exception {
  const SkillRefusedException(this.message, {this.issues = const []});
  final String message;
  final List<SkillIssue> issues;
}

/// What the Skills screen needs from the backend (a fake in tests). Starting a skill is not here: it is a chat message
/// ([Skill.runMessage]), so approvals, history and Stop are the chat's own.
abstract class SkillsApi {
  /// The user's own skills, then the built-in ones. Throws [SkillsDisabledException] when the server has them off.
  Future<SkillList> list();

  /// The newest runs of one skill.
  Future<List<SkillRun>> runs(String skillId);
  Future<void> setEnabled(String skillId, {required bool enabled});
  Future<void> delete(String skillId);

  /// Lets PAI write a skill, or change [current] as described. Nothing is stored. Throws [SkillRefusedException].
  Future<WrittenDraft> write(String description, {SkillDraft? current});

  /// Stores [draft] as a new skill, or as the new content of [skillId]. Throws [SkillRefusedException].
  Future<void> save(SkillDraft draft, {String? skillId});

  /// Forgets the draft PAI wrote last.
  Future<void> discardDraft();

  /// What [message] would do with the user's skills. Nothing runs.
  Future<SkillMatch> match(String message);

  /// The user's own copy of a skill that comes with PAI. Throws [SkillRefusedException].
  Future<Skill> copy(String skillId);

  /// What PAI's newer version would change in a copy: lines starting with "- " go, lines with "+ " come.
  Future<List<String>> originalChanges(String skillId);

  /// Takes PAI's newer version, or keeps the copy and stops mentioning that version.
  Future<void> settleOriginal(String skillId, {required bool take});
}

class HttpSkillsApi implements SkillsApi {
  HttpSkillsApi(this.api);
  final ApiClient api;

  static const int _runsShown = 10;

  @override
  Future<SkillList> list() async {
    try {
      final raw = await api.get('/skills');
      final rows = raw is Map && raw['skills'] is List ? raw['skills'] as List : const <Object?>[];
      return SkillList(
        skills: [for (final r in rows) ?Skill.tryParse(r)],
        pending: raw is Map ? WrittenDraft.tryParse(raw['pending']) : null,
      );
    } on ApiException catch (e) {
      final body = e.body, detail = body is Map ? body['detail'] : null;
      if (e.statusCode == 403 && detail is Map && detail['code'] == 'skills_disabled') {
        throw const SkillsDisabledException();
      }
      rethrow;
    }
  }

  /// Whether the server has skills on. An error reads as no: the caller only hides a button.
  Future<bool> available() async {
    try {
      await list();
      return true;
    } catch (_) {
      return false;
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

  /// A refusal the server explained becomes [SkillRefusedException]; anything else stays as it is.
  Future<T> _explained<T>(Future<T> Function() call) async {
    try {
      return await call();
    } on ApiException catch (e) {
      final body = e.body, detail = body is Map ? body['detail'] : null;
      if (detail is! Map || detail['message'] is! String) rethrow;
      throw SkillRefusedException(detail['message'] as String, issues: SkillIssue.parseList(detail['issues']));
    }
  }

  @override
  Future<WrittenDraft> write(String description, {SkillDraft? current}) => _explained(() async {
    final raw = await api.post('/skills/draft', {'description': description.trim(), 'current': ?current?.toJson()});
    return WrittenDraft.tryParse(raw) ?? (throw const FormatException('unexpected draft response'));
  });

  @override
  Future<void> save(SkillDraft draft, {String? skillId}) => _explained(() async {
    if (skillId == null) {
      await api.post('/skills', draft.toJson());
    } else {
      await api.put('/skills/${Uri.encodeComponent(skillId)}', draft.toJson());
    }
  });

  @override
  Future<void> discardDraft() async {
    await api.delete('/skills/draft');
  }

  @override
  Future<SkillMatch> match(String message) async =>
      SkillMatch.parse(await api.post('/skills/dry-run', {'text': message.trim()}));

  @override
  Future<Skill> copy(String skillId) => _explained(
    () async =>
        Skill.tryParse(await api.post('/skills/${Uri.encodeComponent(skillId)}/copy', const {})) ??
        (throw const FormatException('unexpected copy response')),
  );

  @override
  Future<List<String>> originalChanges(String skillId) async {
    final raw = await api.get('/skills/${Uri.encodeComponent(skillId)}/original');
    return raw is Map && raw['changes'] is List ? (raw['changes'] as List).whereType<String>().toList() : const [];
  }

  @override
  Future<void> settleOriginal(String skillId, {required bool take}) async {
    await api.post('/skills/${Uri.encodeComponent(skillId)}/original', {'take': take});
  }
}
