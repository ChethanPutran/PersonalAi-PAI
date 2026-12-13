/// A ready-made request for the Home gallery, and the plugins it needs.
///
/// Every text is a complete request that the planner can run as written; nothing here picks a tool, the plugin ids
/// only say what the user must have switched on for the request to work.
class StarterGoal {
  /// Creates a goal.
  const StarterGoal(this.text, {this.needs = const []});

  /// The request, as it goes into the Home input.
  final String text;

  /// Plugin ids that must all be available (built-in plugin switched on, or a device plugin enabled on a device).
  /// Empty: it works for everyone.
  final List<String> needs;
}

/// Display names for the plugin ids [kStarterGoals] uses, for "Needs Web search".
const Map<String, String> kStarterPluginNames = {
  'web_search': 'Web search',
  'maps': 'Maps',
  'documents': 'Documents',
  'notes': 'Notes',
  'agent': 'Agent',
  'camera': 'Camera',
  'files': 'Files',
  'system_server': 'Server system info',
  'git_server': 'Git (server)',
};

/// The curated gallery. Plugin ids are the ones in `plugin_registry/plugins` and the built-in plugins the user switches
/// on; `test/home/starter_goals_test.dart` checks they exist.
const List<StarterGoal> kStarterGoals = [
  StarterGoal('Remind me to stretch every day at 5 pm.'),
  StarterGoal("Search the web for today's top technology news and summarize it.", needs: ['web_search']),
  StarterGoal('Find a pharmacy near me that is open now.', needs: ['maps']),
  StarterGoal('Make a note to call the dentist tomorrow morning.', needs: ['notes']),
  StarterGoal('Summarize the document I uploaded.', needs: ['documents']),
  StarterGoal('Take a photo with my phone.', needs: ['camera']),
  StarterGoal('List the files in my Downloads folder, newest first.', needs: ['files']),
  StarterGoal('How much disk space is left on my server?', needs: ['system_server']),
  StarterGoal('Show the latest commits in my project repository on the server.', needs: ['git_server']),
  StarterGoal('Start an agent that keeps an eye on my server and tells me what it finds.', needs: ['agent']),
];

/// [goals] split by what the user has now: those that can run, and those missing some plugin (with the names to show).
({List<StarterGoal> ready, List<(StarterGoal, List<String>)> locked}) splitStarters(
  Iterable<StarterGoal> goals,
  bool Function(String pluginId) isAvailable,
) {
  final ready = <StarterGoal>[];
  final locked = <(StarterGoal, List<String>)>[];
  for (final goal in goals) {
    final missing = [
      for (final id in goal.needs)
        if (!isAvailable(id)) kStarterPluginNames[id] ?? id,
    ];
    if (missing.isEmpty) {
      ready.add(goal);
    } else {
      locked.add((goal, missing));
    }
  }
  return (ready: ready, locked: locked);
}
