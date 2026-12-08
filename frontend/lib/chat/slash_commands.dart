/// One slash command the server answers without calling the model (`GET /chat/commands`).
class SlashCommand {
  const SlashCommand({
    required this.name,
    required this.usage,
    required this.summary,
  });
  final String name;
  final String usage;
  final String summary;

  /// Takes arguments (`/usage [month]`): picking it leaves the cursor after a space instead of being ready to send.
  bool get takesArguments => usage.contains('[');

  static SlashCommand? tryParse(Object? j) {
    if (j is! Map || j['name'] == null) return null;
    final name = j['name'].toString();
    return SlashCommand(
      name: name,
      usage: (j['usage'] ?? '/$name').toString(),
      summary: (j['summary'] ?? '').toString(),
    );
  }
}

/// `/new` is handled by the app itself; the server's list may not include it.
const kLocalSlashCommands = [
  SlashCommand(name: 'new', usage: '/new', summary: 'Start a new chat'),
];

/// The commands to offer for [text]: only while the user is typing the command name itself (`/` then letters),
/// never once an argument or a space has been typed. Same rule as the website's menu.
List<SlashCommand> matchSlashCommands(String text, List<SlashCommand> all) {
  final m = RegExp(r'^/([A-Za-z0-9_-]*)$').firstMatch(text);
  if (m == null) return const [];
  final prefix = m.group(1)!.toLowerCase();
  return [
    for (final c in all)
      if (c.name.toLowerCase().startsWith(prefix)) c,
  ];
}

/// What the input shows after picking [c].
String slashCompletion(SlashCommand c) =>
    '/${c.name}${c.takesArguments ? ' ' : ''}';
