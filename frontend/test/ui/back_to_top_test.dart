import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/widgets/back_to_top.dart';

void main() {
  testWidgets('appears after scrolling down and jumps back to the top', (t) async {
    final c = ScrollController();
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: BackToTop(
            child: ListView.builder(
              controller: c,
              itemCount: 100,
              itemBuilder: (_, i) => SizedBox(height: 60, child: Text('row $i')),
            ),
          ),
        ),
      ),
    );
    double opacity() => t.widget<AnimatedOpacity>(find.byType(AnimatedOpacity)).opacity;
    expect(opacity(), 0);

    c.jumpTo(2000);
    await t.pumpAndSettle();
    expect(opacity(), 1);

    await t.tap(find.byKey(const Key('back-to-top')));
    await t.pumpAndSettle();
    expect(c.offset, 0);
    expect(opacity(), 0);
  });
}
