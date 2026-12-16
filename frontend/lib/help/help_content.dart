/// What the user can ask PAI. Mirrors the web Help page (`src/pai/api/user/help.html`): keep the two in step.
class HelpTopic {
  const HelpTopic({required this.title, required this.needs, required this.can, required this.say});
  final String title;

  /// What must be in place for it to work.
  final String needs;
  final List<String> can;

  /// An example sentence to say or type.
  final String say;
}

const kHelpIntro =
    'Type or say a goal in plain words. PAI plans the steps and runs them on the right device, '
    'which does not have to be the one you are talking to. What is available depends on the plugins installed '
    'and enabled, and on which of your devices are online.';

const List<HelpTopic> kHelpTopics = [
  HelpTopic(
    title: 'Chat and answers',
    needs: 'Always available',
    can: ['Questions, explanations, advice, rough guesses', '"What can you do?"'],
    say: "I'm feeling hot. Can you guess the temperature?",
  ),
  HelpTopic(
    title: 'Reminders and schedules',
    needs: 'Built in. The target device must allow remote use.',
    can: [
      'One-time, repeating (every N minutes or hours) and cron schedules',
      'Create, list and delete them',
      'Check your running and past tasks',
    ],
    say: 'Remind me to call mom at 6pm tomorrow.',
  ),
  HelpTopic(
    title: 'Camera',
    needs: 'Camera plugin on the phone. Asks every time.',
    can: ['Take a photo or record a video', 'Save a copy to the gallery'],
    say: 'Take a photo with the back camera and save it to my gallery.',
  ),
  HelpTopic(
    title: 'Location, contacts, device',
    needs: 'Plugins on the device',
    can: ['Where you are now', 'Search or get a contact', 'Battery, model and other device info'],
    say: 'Where am I?',
  ),
  HelpTopic(
    title: 'Notifications, flashlight, volume, media',
    needs: 'Plugins on the device',
    can: ['Send a notification to a device', 'Flashlight on or off', 'Set the volume, control playback'],
    say: 'Turn on the flashlight on my phone.',
  ),
  HelpTopic(
    title: 'Clipboard',
    needs: 'Clipboard plugin',
    can: ['Read what is on the clipboard', 'Copy text to it'],
    say: "Copy this address to my phone's clipboard.",
  ),
  HelpTopic(
    title: 'Apps',
    needs: 'Apps plugin',
    can: ['List, launch and open apps'],
    say: 'Open the calculator on my phone.',
  ),
  HelpTopic(
    title: 'Files',
    needs: 'Files plugin. Limited to the folders you allowed.',
    can: ['List, read, write, copy and move files; check file info', 'Delete files (asks first)'],
    say: 'List the PDFs in my downloads folder on the server.',
  ),
  HelpTopic(
    title: 'Browser',
    needs: 'Browser plugin on a device',
    can: ['Open a page, fill in a form, make a booking'],
    say: 'Open the browser on the server and go to wikipedia.org.',
  ),
  HelpTopic(
    title: 'Computer control',
    needs: 'Computer control plugin, ready on the device',
    can: [
      'Look at the screen; click, long-press, type, press keys, scroll, swipe',
      'List, launch and check the foreground app',
      'Ask for its status to see what is missing',
    ],
    say: 'Check if computer control is ready on my phone.',
  ),
  HelpTopic(
    title: 'Agents',
    needs: 'Turn on the Agent plugin first',
    can: [
      'Start a long-running agent for a multi-step goal',
      'Message it, check on it, list your agents, stop it',
      'Agents only use what you already have, and approvals still apply',
    ],
    say: 'Start an agent to open Settings on my phone and turn on Bluetooth.',
  ),
];

const List<(String, String)> kAgentHelp = [
  ('Start', '"Start an agent called Researcher to find the cheapest flight tomorrow."'),
  ('Talk to it', '"Tell agent Researcher to look only at morning flights." Also use this to answer its questions.'),
  ('Check', '"How is my agent doing?" or "List my agents."'),
  ('Stop', '"Stop the Researcher agent."'),
];

const kAgentBudgetNote = 'Default budget is 25 steps, up to 100. An agent can never start other agents.';

const List<String> kHelpGoodToKnow = [
  'Risky actions (camera, keyboard and mouse control, shell commands, deleting files) ask for your approval, and voice can never approve them. Confirm on screen.',
  'Each device has its own switches for remote install and remote use, off by default. With remote use off, that device refuses plugin requests from your other devices, including schedules.',
  'Scheduled actions that need approval run only after you approve them in Reminders.',
  'If something is missing, install and enable its plugin from the Plugins screen or Settings.',
];

/// Common questions, shown under the topics in the quiet look's Help (a question and its plain answer).
const List<(String, String)> kHelpQuestions = [
  (
    'Why does PAI ask before some actions?',
    'Anything that can change or delete your things, control your keyboard or camera, or costs money asks first. '
        'High-risk steps such as shell commands ask every time, and approval is never accepted by voice.',
  ),
  (
    'Can a request run on a different device?',
    'Yes. The device you ask on does not have to do the work: PAI picks one of your connected devices that has the '
        'plugin. That device must allow remote use (its switch is off until you turn it on).',
  ),
  (
    'What happens if a device is offline?',
    'Steps that need it cannot run until it reconnects, and PAI says which device was missing. Live logs, the '
        'terminal and file transfers work only while the device is connected.',
  ),
  (
    'Where is my data kept?',
    'On your PAI server: notes, uploaded files, history and what PAI remembers. The text of a request goes to the '
        'model service your admin chose.',
  ),
  (
    'How do I talk to an agent?',
    'Say "Start an agent called Researcher to ...", then "Tell agent Researcher to ..." to steer it or answer its '
        'questions, "How is my agent doing?" to check, and "Stop the Researcher agent." when you are done. $kAgentBudgetNote',
  ),
  (
    'Why did an automation not run?',
    'A scheduled action that needs approval runs only after you approve it, and the device it runs on must allow '
        'remote use.',
  ),
];
