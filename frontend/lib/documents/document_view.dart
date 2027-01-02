// lib/documents/document_view.dart
//
// How the Documents tab opens a file (PAI-FE-015). Simple types are shown inside the app: text, Markdown, CSV/TSV as
// a table, pictures. Every other type is handed to the device's own app for it (a PDF viewer, Word, Excel...),
// because only that app shows it faithfully. A few types are never handed out: anything that can run code when
// opened (HTML and SVG run scripts in a browser, programs and installers), so they are shown as text or not at all.
//
// Pure rules and parsing only (no widgets, no platform calls): the opener is `document_opener.dart`.
import 'dart:convert';
import 'dart:typed_data';

/// How a file is shown inside the app.
enum DocPreviewKind { text, markdown, table, image }

/// Text shown in the app is cut here (characters) so a huge log cannot freeze the screen; the note says so.
const int kPreviewMaxTextChars = 200000;

/// A table shows at most this many rows (after the header) and columns.
const int kPreviewMaxTableRows = 500;
const int kPreviewMaxTableCols = 40;

/// Larger pictures are opened in the device's app instead (decoding them in the app costs too much memory).
const int kPreviewMaxImageBytes = 20 * 1024 * 1024;

/// Above this size the user is asked before the file is fetched to open it.
const int kConfirmOpenAboveBytes = 10 * 1024 * 1024;

const _markdown = {'md', 'markdown'};
const _tables = {'csv', 'tsv'};
const _images = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'};

/// Text types shown in the app. Also the active-content types below that are text (shown as source, never run).
const _text = {
  'txt', 'text', 'log', 'rst', 'json', 'jsonl', 'ndjson', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'conf', 'env', //
  'properties', 'tex', 'srt', 'vtt', 'sql', 'diff', 'patch', 'py', 'dart', 'java', 'kt', 'c', 'h', 'cpp', 'hpp', //
  'cs', 'go', 'rs', 'rb', 'php', 'pl', 'lua', 'r', 'swift', 'ts', 'css', 'scss', 'proto', 'gradle', //
  'html', 'htm', 'xhtml', 'svg', 'xml', 'js', 'mjs', 'cjs',
};

/// Never handed to another app: they can run code when opened (a browser runs an HTML or SVG file's scripts; an
/// installer or launcher runs a program). The server refuses most of them already (`BLOCKED_EXTENSIONS` in
/// `src/pai/documents/formats.py`); this list repeats them because the app must not rely on that alone.
const _neverOutside = {
  'html', 'htm', 'xhtml', 'shtml', 'svg', 'svgz', 'xml', 'xsl', 'xslt', 'js', 'mjs', 'cjs', 'jse', 'vbs', 'vbe', //
  'wsf', 'wsh', 'hta', 'desktop', 'sh', 'bash', 'zsh', 'command', 'run', 'bin', 'exe', 'dll', 'bat', 'cmd', 'com', //
  'msi', 'msp', 'scr', 'pif', 'cpl', 'msc', 'ps1', 'psm1', 'ps1xml', 'reg', 'lnk', 'url', 'jar', 'apk', 'aab', //
  'dmg', 'pkg', 'app', 'deb', 'rpm', 'appimage', 'flatpakref', 'snap', 'so', 'dylib', 'gadget', 'xlsm', 'docm', //
  'pptm', 'xlsb', 'dotm', 'potm', 'ppam', 'xlam', 'sldm', 'py', 'pyw', 'pl', 'rb', 'php', 'lua',
};

/// The file's extension, lower case, without the dot ('' when it has none).
String extensionOf(String filename) {
  final base = filename.split(RegExp(r'[/\\]')).last;
  final dot = base.lastIndexOf('.');
  return dot <= 0 ? '' : base.substring(dot + 1).toLowerCase();
}

/// How [filename] is shown inside the app, or null when it is not (it is opened in the device's app).
DocPreviewKind? previewKindFor(String filename) {
  final ext = extensionOf(filename);
  if (_markdown.contains(ext)) return DocPreviewKind.markdown;
  if (_tables.contains(ext)) return DocPreviewKind.table;
  if (_images.contains(ext)) return DocPreviewKind.image;
  if (_text.contains(ext)) return DocPreviewKind.text;
  return null;
}

/// Whether [filename] may be handed to another app on this device.
bool mayOpenOutside(String filename) => !_neverOutside.contains(extensionOf(filename));

/// What the in-app viewer shows.
sealed class DocPreview {
  const DocPreview();
}

/// Plain text (or Markdown), cut at [kPreviewMaxTextChars] when longer.
class TextPreview extends DocPreview {
  const TextPreview(this.text, {required this.markdown, required this.totalChars});
  final String text;
  final bool markdown;
  final int totalChars;
  bool get truncated => text.length < totalChars;
}

/// Rows of a CSV/TSV file; [rows] starts with the header row.
class TablePreview extends DocPreview {
  const TablePreview(this.rows, {required this.totalRows, required this.columnsCut});
  final List<List<String>> rows;

  /// Every row in the file, the header included.
  final int totalRows;

  /// True when some row had more than [kPreviewMaxTableCols] cells.
  final bool columnsCut;
  bool get rowsCut => rows.length < totalRows;
}

/// A picture, decoded by the viewer.
class ImagePreview extends DocPreview {
  const ImagePreview(this.bytes);
  final Uint8List bytes;
}

/// The preview of [filename] from its [bytes], or null when it cannot be shown in the app (not a preview type, a
/// "text" file that is really binary, a picture too large).
DocPreview? buildPreview(String filename, List<int> bytes) {
  final kind = previewKindFor(filename);
  switch (kind) {
    case null:
      return null;
    case DocPreviewKind.image:
      return bytes.length > kPreviewMaxImageBytes ? null : ImagePreview(Uint8List.fromList(bytes));
    case DocPreviewKind.text || DocPreviewKind.markdown:
      final text = decodeText(bytes);
      if (text == null) return null;
      return TextPreview(
        text.length > kPreviewMaxTextChars ? text.substring(0, kPreviewMaxTextChars) : text,
        markdown: kind == DocPreviewKind.markdown,
        totalChars: text.length,
      );
    case DocPreviewKind.table:
      final text = decodeText(bytes);
      if (text == null) return null;
      return parseDelimited(text, separator: extensionOf(filename) == 'tsv' ? '\t' : ',');
  }
}

/// [bytes] as text (UTF-8, a broken sequence shown as �), or null when they are not text (a NUL byte in the first
/// 8 KB, the same test the server uses).
String? decodeText(List<int> bytes) {
  final head = bytes.length > 8192 ? bytes.sublist(0, 8192) : bytes;
  if (head.contains(0)) return null;
  var text = utf8.decode(bytes, allowMalformed: true);
  if (text.startsWith('\uFEFF')) text = text.substring(1); // byte order mark
  return text;
}

/// Reads CSV (RFC 4180: quoted cells, "" inside quotes, line breaks inside quotes) or TSV. Keeps the first
/// [maxRows] rows after the header and [maxCols] columns; counts every row.
TablePreview parseDelimited(
  String text, {
  String separator = ',',
  int maxRows = kPreviewMaxTableRows,
  int maxCols = kPreviewMaxTableCols,
}) {
  final rows = <List<String>>[];
  var total = 0;
  var colsCut = false;
  var row = <String>[];
  final cell = StringBuffer();
  var quoted = false;
  var rowHasContent = false;

  void endCell() {
    if (row.length < maxCols) {
      row.add(cell.toString());
    } else {
      colsCut = true;
    }
    cell.clear();
  }

  void endRow() {
    endCell();
    if (rowHasContent || row.any((c) => c.isNotEmpty)) {
      total++;
      if (rows.length <= maxRows) rows.add(row);
    }
    row = <String>[];
    rowHasContent = false;
  }

  for (var i = 0; i < text.length; i++) {
    final ch = text[i];
    if (quoted) {
      if (ch == '"') {
        if (i + 1 < text.length && text[i + 1] == '"') {
          cell.write('"');
          i++;
        } else {
          quoted = false;
        }
      } else {
        cell.write(ch);
      }
    } else if (ch == '"' && cell.isEmpty) {
      quoted = true;
      rowHasContent = true;
    } else if (ch == separator) {
      endCell();
      rowHasContent = true;
    } else if (ch == '\n' || ch == '\r') {
      if (ch == '\r' && i + 1 < text.length && text[i + 1] == '\n') i++;
      endRow();
    } else {
      cell.write(ch);
    }
  }
  if (cell.isNotEmpty || row.isNotEmpty || quoted) endRow();
  return TablePreview(rows, totalRows: total, columnsCut: colsCut);
}
