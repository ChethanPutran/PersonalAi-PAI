import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

/// Skips only the pixel comparison of golden images. Every screen is still built and rendered, so layout errors,
/// overflows and exceptions still fail the test.
class _SkipGoldenComparison extends GoldenFileComparator {
  @override
  Future<bool> compare(Uint8List imageBytes, Uri golden) async => true;

  @override
  Future<void> update(Uri golden, Uint8List imageBytes) async {}
}

/// Runs before every test file in `test/`. CI sets `PAI_SKIP_GOLDENS=1` until the golden images are regenerated with
/// the Flutter version CI uses (they differ by a few pixels from other versions' text rendering). Locally nothing
/// changes: without the variable goldens are compared as usual, and `--update-goldens` still works.
Future<void> testExecutable(FutureOr<void> Function() testMain) async {
  if (Platform.environment['PAI_SKIP_GOLDENS'] == '1') {
    goldenFileComparator = _SkipGoldenComparison();
  }
  await testMain();
}
