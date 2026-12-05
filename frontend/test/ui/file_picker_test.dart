// The document and transfer pickers go through file_picker 13: a static `FilePicker.pickFiles()` that returns a
// list, empty when the user cancels. A fake platform stands in for the native dialog.
import 'dart:io';
import 'dart:typed_data';

import 'package:cross_file/cross_file.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart';
import 'package:plugin_platform_interface/plugin_platform_interface.dart';

/// A picked file. `uri` is a file:// URI for a local file, or a content:// URI (Android) which has no local path.
base class _TestFile extends PlatformFile {
  _TestFile(this.uri, this.bytes);
  @override
  final Uri uri;
  @override
  String get name => 'notes.txt';
  final List<int> bytes;

  @override
  XFile get xFile => XFile.fromData(Uint8List.fromList(bytes), name: name);
  @override
  int? lengthSync() => bytes.length;
  @override
  Future<int?> length() async => bytes.length;
  @override
  Future<Uint8List> readAsBytes() async => Uint8List.fromList(bytes);
  @override
  Stream<Uint8List> readAsByteStream() => Stream.value(Uint8List.fromList(bytes));
}

class _FakePicker extends FilePickerPlatform with MockPlatformInterfaceMixin {
  _FakePicker(this.result);
  List<PlatformFile> result;
  FileType? lastType;
  List<String>? lastExtensions;

  @override
  Future<List<PlatformFile>> pickFiles({
    String? dialogTitle,
    String? initialDirectory,
    FileType type = FileType.any,
    List<String>? allowedExtensions,
    Function(FilePickerStatus)? onFileLoading,
    int compressionQuality = 0,
    AndroidOptions androidOptions = const AndroidOptions(),
    DarwinOptions darwinOptions = const DarwinOptions(),
    WindowsOptions windowsOptions = const WindowsOptions(),
    LinuxOptions linuxOptions = const LinuxOptions(),
    WebOptions webOptions = const WebOptions(),
  }) async {
    lastType = type;
    lastExtensions = allowedExtensions;
    return result;
  }
}

void main() {
  late Directory dir;
  late File file;
  late FilePickerPlatform original;

  setUp(() {
    original = FilePickerPlatform.instance;
    dir = Directory.systemTemp.createTempSync('pai_picker_');
    file = File('${dir.path}/notes.txt')..writeAsStringSync('hello');
  });

  tearDown(() {
    FilePickerPlatform.instance = original;
    dir.deleteSync(recursive: true);
  });

  PlatformFile local() => _TestFile(Uri.file(file.path), 'hello'.codeUnits);
  PlatformFile content() => _TestFile(Uri.parse('content://media/external/file/42'), 'hello'.codeUnits);

  group('browseForDocument', () {
    test('returns the name and bytes of the chosen file and filters by the upload extensions', () async {
      final fake = _FakePicker([local()]);
      FilePickerPlatform.instance = fake;

      final r = await browseForDocument();

      expect(r, isNotNull);
      expect(r!.name, 'notes.txt');
      expect(String.fromCharCodes(r.bytes), 'hello');
      expect(fake.lastType, FileType.custom);
      expect(fake.lastExtensions, kUploadExtensions);
    });

    test('cancelling (empty list) returns null', () async {
      FilePickerPlatform.instance = _FakePicker([]);
      expect(await browseForDocument(), isNull);
    });

    test('a content:// pick (Android, no local path) still returns its bytes', () async {
      FilePickerPlatform.instance = _FakePicker([content()]);
      final r = await browseForDocument();
      expect(r, isNotNull);
      expect(String.fromCharCodes(r!.bytes), 'hello');
    });
  });

  group('browseForFile', () {
    test('returns the path, name and size of the chosen file', () async {
      final fake = _FakePicker([local()]);
      FilePickerPlatform.instance = fake;

      final r = await browseForFile();

      expect(r, isNotNull);
      expect(r!.path, file.path);
      expect(r.name, 'notes.txt');
      expect(r.size, 5);
      expect(fake.lastType, FileType.any);
    });

    test('cancelling (empty list) returns null', () async {
      FilePickerPlatform.instance = _FakePicker([]);
      expect(await browseForFile(), isNull);
    });

    test('a pick without a local path returns null (a transfer needs a file on disk)', () async {
      FilePickerPlatform.instance = _FakePicker([content()]);
      expect(await browseForFile(), isNull);
    });
  });
}
