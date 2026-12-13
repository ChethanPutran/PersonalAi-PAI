import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/chat_service.dart';
import 'package:pai_mobile/chat/slash_commands.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

class _Api extends ApiClient {
  _Api({this.fail = false}) : super(baseUrl: 'http://x', apiPrefix: '/api/v1');
  final bool fail;
  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    if (fail) throw Exception('offline');
    return {
      'commands': [
        {'name': 'usage', 'usage': '/usage [month]', 'summary': 'What you have spent'},
        {'name': 'help', 'usage': '/help', 'summary': 'List the commands'},
        {'name': 'junk'},
        'garbage',
      ],
    };
  }
}

void main() {
  const all = [
    SlashCommand(name: 'usage', usage: '/usage [month]', summary: 's'),
    SlashCommand(name: 'help', usage: '/help', summary: 's'),
    SlashCommand(name: 'why', usage: '/why', summary: 's'),
  ];

  test('the menu shows only while the command name itself is being typed', () {
    expect(matchSlashCommands('/', all).map((c) => c.name), ['usage', 'help', 'why']);
    expect(matchSlashCommands('/u', all).map((c) => c.name), ['usage']);
    expect(matchSlashCommands('/HE', all).map((c) => c.name), ['help']);
    expect(matchSlashCommands('/zzz', all), isEmpty);
    expect(matchSlashCommands('hello /u', all), isEmpty);
    expect(matchSlashCommands('/usage ', all), isEmpty); // an argument is being typed
    expect(matchSlashCommands('', all), isEmpty);
  });

  test('picking a command that takes arguments leaves a space, others do not', () {
    expect(slashCompletion(all[0]), '/usage ');
    expect(slashCompletion(all[1]), '/help');
  });

  test('the server list is parsed defensively and /new is always offered', () async {
    final cmds = await ChatService(_Api()).listSlashCommands();
    expect(cmds.map((c) => c.name), ['usage', 'help', 'junk', 'new']);
    expect(cmds.firstWhere((c) => c.name == 'junk').usage, '/junk');
    final offline = await ChatService(_Api(fail: true)).listSlashCommands();
    expect(offline.map((c) => c.name), ['new']);
  });

  testWidgets('the menu lists usage and summary, and tapping a row picks it', (t) async {
    SlashCommand? picked;
    await t.pumpWidget(
      MaterialApp(
        theme: PaiTheme.dark(),
        home: Scaffold(
          body: SlashCommandMenu(commands: all, selected: 0, onPick: (c) => picked = c),
        ),
      ),
    );
    expect(find.text('/usage [month]'), findsOneWidget);
    await t.tap(find.byKey(const Key('slash-help')));
    expect(picked?.name, 'help');
  });

  testWidgets('no commands, no menu', (t) async {
    await t.pumpWidget(
      MaterialApp(
        theme: PaiTheme.dark(),
        home: Scaffold(
          body: SlashCommandMenu(commands: const [], selected: 0, onPick: (_) {}),
        ),
      ),
    );
    expect(find.byType(ListTile), findsNothing);
  });
}
