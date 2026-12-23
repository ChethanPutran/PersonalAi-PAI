import 'package:flutter/material.dart';

import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

/// The frame of the Integrations pages in either look: title, Back, and a scrolling list.
class IntegrationScaffold extends StatelessWidget {
  const IntegrationScaffold({super.key, required this.title, required this.children});
  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final list = ListView(padding: EdgeInsets.all(phone ? PaiSpacing.lg : 28), children: children);
    if (d.brackets) {
      return HudScaffold(
        appBar: HudAppBar(title: title),
        body: list,
      );
    }
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            PaiPageHeader(
              title: title,
              leading: PaiIconButton(
                glyph: PaiGlyphs.back,
                tooltip: 'Back',
                onPressed: () => Navigator.of(context).pop(),
              ),
            ),
            Expanded(child: list),
          ],
        ),
      ),
    );
  }
}
