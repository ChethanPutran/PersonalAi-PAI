import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';

/// Opens an address in the browser; false when there is none. A fake in tests.
typedef BrowserLauncher = Future<bool> Function(Uri address);

Future<bool> openInBrowser(Uri address) => launchUrl(address, mode: LaunchMode.externalApplication);

/// Sends the user to [service]'s own sign-in in the browser. What came of it shows when they return to the app: the
/// screens load again then. The link can also be copied, for a server that only a browser on another machine reaches.
Future<void> signInToIntegration(
  BuildContext context,
  IntegrationsApi api,
  Integration service, {
  required BrowserLauncher open,
}) async {
  final messenger = ScaffoldMessenger.maybeOf(context);
  void say(String text, {SnackBarAction? action}) {
    messenger?.hideCurrentSnackBar();
    messenger?.showSnackBar(SnackBar(content: Text(text), action: action));
  }

  try {
    final address = await api.signInLink(service.id);
    final opened = await open(address);
    say(
      opened ? 'Sign in to ${service.name} in your browser, then come back here.' : "Couldn't open your browser.",
      action: SnackBarAction(
        label: 'Copy link',
        onPressed: () => unawaited(Clipboard.setData(ClipboardData(text: '$address'))),
      ),
    );
  } on IntegrationRefusedException catch (e) {
    say(e.message);
  } catch (_) {
    say("Couldn't start signing in to ${service.name}. Try again.");
  }
}
