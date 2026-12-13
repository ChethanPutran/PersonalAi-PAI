import 'package:firebase_core/firebase_core.dart';
import 'package:flutter/material.dart';
import 'app.dart';
import 'config/app_config.dart';
import 'config/app_env.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await loadAppEnv();
  await AppConfig.loadSavedServer(); // the server address the user chose in the app, if any

  try {
    await Firebase.initializeApp();
  } catch (_) {
    // Allows the app to boot without firebase config.
  }
  runApp(const PaiApp());
}
