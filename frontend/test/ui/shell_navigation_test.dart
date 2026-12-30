import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/shell/tab_navigator.dart';
import 'package:pai_mobile/ui/shell/tab_switcher.dart';

import 'golden_harness.dart';

class _Screen extends StatelessWidget {
  const _Screen(this.label);
  final String label;
  @override
  Widget build(BuildContext context) => Column(
    children: [
      Text('screen: $label'),
      TextButton(
        key: Key('open-$label'),
        onPressed: () => Navigator.of(context).push<void>(
          MaterialPageRoute<void>(
            builder: (c) => Column(
              children: [
                Text('detail: $label'),
                TextButton(key: Key('close-$label'), onPressed: () => Navigator.of(c).pop(), child: const Text('x')),
              ],
            ),
          ),
        ),
        child: const Text('open'),
      ),
      TextButton(
        key: Key('open-kept-$label'),
        onPressed: () => Navigator.of(context).push<void>(PaiKeptPageRoute<void>(builder: (_) => Text('kept: $label'))),
        child: const Text('open kept'),
      ),
      TextButton(
        key: Key('open-unsaved-$label'),
        onPressed: () => Navigator.of(
          context,
        ).push<void>(MaterialPageRoute<void>(builder: (_) => PopScope(canPop: false, child: Text('unsaved: $label')))),
        child: const Text('open unsaved'),
      ),
    ],
  );
}

class _Host extends StatefulWidget {
  const _Host();
  @override
  State<_Host> createState() => _HostState();
}

class _HostState extends State<_Host> {
  int index = 0;
  void jump(int i) => setState(() => index = i);
  @override
  Widget build(BuildContext context) {
    final tabs = PaiTab.visible;
    return PaiShell(
      index: index,
      onSelect: (i) => setState(() => index = i),
      onSignOut: () {},
      animateBackground: false,
      destinations: [for (final t in tabs) t.destination],
      body: PaiTabSwitcher(index: index, children: [for (final t in tabs) _Screen(t.label)]),
    );
  }
}

Finder _shown(String text) => find.text(text, skipOffstage: true);

void main() {
  setUpAll(loadPaiFonts);

  testWidgets('More -> A -> back to More -> B shows B', (t) async {
    await pumpHud(t, const _Host(), size: const Size(390, 844), look: AppLook.quiet);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('more-Documents')));
    await t.pumpAndSettle();
    expect(_shown('screen: Documents'), findsOneWidget);
    await t.tap(find.byKey(const Key('more-back')));
    await t.pumpAndSettle();
    await t.scrollUntilVisible(find.byKey(const Key('more-Agents')), -100, scrollable: find.byType(Scrollable).first);
    await t.tap(find.byKey(const Key('more-Agents')));
    await t.pumpAndSettle();
    expect(_shown('screen: Agents'), findsOneWidget);
    expect(_shown('screen: Documents'), findsNothing);
  });

  testWidgets('More opens again where it was scrolled to, after a screen opened from it', (t) async {
    await pumpHud(t, const _Host(), size: const Size(390, 844), look: AppLook.quiet);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    final list = find.descendant(of: find.byKey(const Key('more-sheet')), matching: find.byType(Scrollable));
    await t.scrollUntilVisible(find.byKey(const Key('more-Notes')), 100, scrollable: list);
    final scrolled = t.state<ScrollableState>(list).position.pixels;
    expect(scrolled, greaterThan(0), reason: 'Notes is below the first screenful of the More page');
    await t.tap(find.byKey(const Key('more-Notes')));
    await t.pumpAndSettle();
    expect(_shown('screen: Notes'), findsOneWidget);
    await t.tap(find.byKey(const Key('more-back')));
    await t.pumpAndSettle();
    expect(t.state<ScrollableState>(list).position.pixels, scrolled);
  });

  testWidgets('primary tab A -> More -> B shows B', (t) async {
    await pumpHud(t, const _Host(), size: const Size(390, 844), look: AppLook.quiet);
    await t.tap(find.byKey(const Key('tab-Devices')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('more-Documents')));
    await t.pumpAndSettle();
    expect(_shown('screen: Documents'), findsOneWidget);
    expect(_shown('screen: Devices'), findsNothing);
  });

  testWidgets('pushed page in a tab, back, then another tab', (t) async {
    await pumpHud(t, const _Host(), size: const Size(390, 844), look: AppLook.quiet);
    await t.tap(find.byKey(const Key('tab-Devices')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('open-Devices')));
    await t.pumpAndSettle();
    expect(_shown('detail: Devices'), findsOneWidget);
    await t.tap(find.byKey(const Key('close-Devices')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('tab-Activity')));
    await t.pumpAndSettle();
    expect(_shown('screen: Activity'), findsOneWidget);
    expect(_shown('screen: Devices'), findsNothing);
  });

  testWidgets('More -> A, open detail, system back, More -> B', (t) async {
    await pumpHud(t, const _Host(), size: const Size(390, 844), look: AppLook.quiet);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('more-Documents')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('open-Documents')));
    await t.pumpAndSettle();
    final handled = await t.binding.handlePopRoute();
    await t.pumpAndSettle();
    expect(handled, isTrue);
    expect(_shown('detail: Documents'), findsNothing);
    await t.tap(find.byKey(const Key('nav-more')));
    await t.pumpAndSettle();
    await t.scrollUntilVisible(find.byKey(const Key('more-Agents')), -100, scrollable: find.byType(Scrollable).first);
    await t.tap(find.byKey(const Key('more-Agents')));
    await t.pumpAndSettle();
    expect(_shown('screen: Agents'), findsOneWidget);
  });

  Future<void> pump(WidgetTester t, {AppLook look = AppLook.quiet, Size size = const Size(390, 844)}) =>
      pumpHud(t, const _Host(), size: size, look: look);
  Future<void> tap(WidgetTester t, String key) async {
    final f = find.byKey(Key(key));
    if (key.startsWith('more-') && key != 'more-back') {
      await t.scrollUntilVisible(f, 100, scrollable: find.byType(Scrollable).first);
      await t.pumpAndSettle();
    }
    await t.tap(f);
    await t.pumpAndSettle();
  }

  Future<void> back(WidgetTester t) async {
    await t.binding.handlePopRoute();
    await t.pumpAndSettle();
  }

  // Every tab, so a tab added later is covered too.
  for (final tab in PaiTab.visible) {
    final other = tab == PaiTab.home ? PaiTab.chat : PaiTab.home;

    testWidgets('phone: ${tab.label} shows its own screen again after a page was left open in it', (t) async {
      await pump(t);
      Future<void> open(PaiTab x) async {
        if (x.phonePrimary) return tap(t, 'tab-${x.label}');
        await tap(t, 'nav-more');
        await tap(t, 'more-${x.label}');
      }

      await open(tab);
      await tap(t, 'open-${tab.label}');
      expect(_shown('detail: ${tab.label}'), findsOneWidget);
      await tap(t, 'tab-${other.label}');
      expect(_shown('screen: ${other.label}'), findsOneWidget);
      await open(tab);
      expect(_shown('screen: ${tab.label}'), findsOneWidget);
      expect(find.text('detail: ${tab.label}', skipOffstage: false), findsNothing);
    });
  }

  testWidgets('a tab reopened by a link in the app (not the tab bar) shows its own screen', (t) async {
    await pump(t);
    final host = t.state<_HostState>(find.byType(_Host));
    Future<void> jump(PaiTab x) async {
      host.jump(x.index);
      await t.pumpAndSettle();
    }

    await jump(PaiTab.profile);
    await tap(t, 'open-Settings');
    await jump(PaiTab.home);
    await jump(PaiTab.profile);
    expect(_shown('screen: Settings'), findsOneWidget);
    expect(_shown('detail: Settings'), findsNothing);
  });

  testWidgets('tapping the open tab again closes its page', (t) async {
    await pump(t);
    await tap(t, 'tab-Devices');
    await tap(t, 'open-Devices');
    await tap(t, 'tab-Devices');
    expect(_shown('screen: Devices'), findsOneWidget);
    expect(_shown('detail: Devices'), findsNothing);
  });

  testWidgets('a running terminal and unsaved changes stay open when the tab is left', (t) async {
    await pump(t);
    for (final kind in ['kept', 'unsaved']) {
      final tab = kind == 'kept' ? 'Devices' : 'Activity';
      await tap(t, 'tab-$tab');
      await tap(t, 'open-$kind-$tab');
      await tap(t, 'tab-Home');
      await tap(t, 'tab-$tab');
      expect(_shown('$kind: $tab'), findsOneWidget);
    }
  });

  testWidgets('system back: page, then its screen, then More, then Home, and only then out of the app', (t) async {
    final handles = <bool>[];
    var left = 0;
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (c) async {
      if (c.method == 'SystemNavigator.setFrameworkHandlesBack') handles.add(c.arguments as bool);
      if (c.method == 'SystemNavigator.pop') left++;
      return null;
    });
    addTearDown(() => t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await pump(t);
    await tap(t, 'nav-more');
    await tap(t, 'more-Settings');
    await tap(t, 'open-Settings');
    expect(handles.last, isTrue);
    await back(t);
    expect(_shown('screen: Settings'), findsOneWidget);
    expect(handles.last, isTrue, reason: 'Android must keep asking the app, or it closes the app');
    await back(t);
    expect(find.byKey(const Key('more-Documents')), findsOneWidget);
    expect(handles.last, isTrue);
    await back(t);
    expect(_shown('screen: Home'), findsOneWidget);
    expect(left, 0);
    expect(handles.last, isFalse);
    await back(t);
    expect(left, 1);
  }, variant: TargetPlatformVariant.only(TargetPlatform.android));

  testWidgets('HUD: system back goes to Home before it leaves the app', (t) async {
    await pump(t, look: AppLook.hud);
    t.state<_HostState>(find.byType(_Host)).jump(PaiTab.devices.index);
    await t.pump(const Duration(milliseconds: 400));
    await t.binding.handlePopRoute();
    await t.pump(const Duration(milliseconds: 400));
    await t.pump(const Duration(milliseconds: 400));
    expect(_shown('screen: Home'), findsOneWidget);
  });

  testWidgets('desktop: the sidebar shows a tab at its own screen too', (t) async {
    await pump(t, size: const Size(1280, 800));
    final host = t.state<_HostState>(find.byType(_Host));
    host.jump(PaiTab.documents.index);
    await t.pumpAndSettle();
    await tap(t, 'open-Documents');
    host.jump(PaiTab.home.index);
    await t.pumpAndSettle();
    host.jump(PaiTab.documents.index);
    await t.pumpAndSettle();
    expect(_shown('screen: Documents'), findsOneWidget);
    expect(_shown('detail: Documents'), findsNothing);
  });
}
