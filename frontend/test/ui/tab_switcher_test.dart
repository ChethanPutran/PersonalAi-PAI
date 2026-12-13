import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/shell/tab_switcher.dart';

class _Counter extends StatefulWidget {
  const _Counter(this.label);
  final String label;
  @override
  State<_Counter> createState() => _CounterState();
}

class _CounterState extends State<_Counter> {
  int taps = 0;
  @override
  Widget build(BuildContext context) =>
      TextButton(onPressed: () => setState(() => taps++), child: Text('${widget.label}:$taps'));
}

void main() {
  testWidgets('keeps tab state, shows only the active tab, fades in', (tester) async {
    Widget app(int i) => MaterialApp(
      home: PaiTabSwitcher(index: i, children: const [_Counter('a'), _Counter('b')]),
    );
    await tester.pumpWidget(app(0));
    await tester.tap(find.text('a:0'));
    await tester.pump();
    expect(find.text('a:1'), findsOneWidget);

    await tester.pumpWidget(app(1));
    await tester.pump(const Duration(milliseconds: 90));
    expect(find.text('b:0'), findsOneWidget);
    await tester.pumpAndSettle();
    expect(find.text('a:1'), findsNothing); // hidden (offstage) after the fade

    await tester.pumpWidget(app(0));
    await tester.pumpAndSettle();
    expect(find.text('a:1'), findsOneWidget); // state survived
  });
}
