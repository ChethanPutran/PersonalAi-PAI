import 'package:flutter_dotenv/flutter_dotenv.dart';

/// Loads the bundled `.env` asset, tolerating an empty or missing file.
///
/// `.env` is gitignored but listed as an asset in `pubspec.yaml`, so release builds (CI) bundle an EMPTY one, and nothing
/// in the app requires a key from it. Without `isOptional` flutter_dotenv throws `EmptyEnvFileError` and the app dies
/// before the first frame.
Future<void> loadAppEnv() => dotenv.load(isOptional: true);
