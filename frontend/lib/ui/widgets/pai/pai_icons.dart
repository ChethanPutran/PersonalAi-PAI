import 'package:flutter/material.dart';

/// A line icon of the quiet look, drawn from SVG path data on a 24 x 24 grid (design PAI-FE-011, the reviewed
/// mockups). [stroke] is stroked with round caps and joins; [fill] (optional) is filled with the same colour.
///
/// The paths are the mockups' own, so the app draws exactly the icons that were reviewed. Only the path commands
/// SVG defines are understood (M L H V C S Q T A Z, absolute and relative); `tool/gen_pai_glyphs.py` writes
/// circles and rectangles as paths.
@immutable
class PaiGlyph {
  const PaiGlyph(this.stroke, {this.fill = ''});

  /// Path data that is stroked.
  final String stroke;

  /// Path data that is filled (a dot in the middle of the brand mark, for instance).
  final String fill;

  @override
  bool operator ==(Object other) => other is PaiGlyph && other.stroke == stroke && other.fill == fill;

  @override
  int get hashCode => Object.hash(stroke, fill);
}

/// Draws a [PaiGlyph] at [size] in [color] (default: the ambient [IconTheme] colour), like [Icon].
class PaiIcon extends StatelessWidget {
  const PaiIcon(this.glyph, {super.key, this.size = 18, this.color, this.strokeWidth = 1.75, this.semanticLabel});

  final PaiGlyph glyph;
  final double size;
  final Color? color;

  /// Stroke width on the 24-unit grid (scaled with [size]); the mockups use 1.75, 2 to 2.2 on small solid buttons.
  final double strokeWidth;
  final String? semanticLabel;

  @override
  Widget build(BuildContext context) {
    final c = color ?? IconTheme.of(context).color ?? DefaultTextStyle.of(context).style.color ?? Colors.black;
    final icon = SizedBox.square(
      dimension: size,
      child: CustomPaint(painter: _GlyphPainter(glyph, c, strokeWidth)),
    );
    if (semanticLabel == null) return ExcludeSemantics(child: icon);
    return Semantics(
      label: semanticLabel,
      child: ExcludeSemantics(child: icon),
    );
  }
}

class _GlyphPainter extends CustomPainter {
  _GlyphPainter(this.glyph, this.color, this.strokeWidth);
  final PaiGlyph glyph;
  final Color color;
  final double strokeWidth;

  static final Map<String, Path> _cache = {};

  static Path _path(String data) => _cache.putIfAbsent(data, () => parseSvgPath(data));

  @override
  void paint(Canvas canvas, Size size) {
    canvas.save();
    canvas.scale(size.width / 24, size.height / 24);
    if (glyph.fill.isNotEmpty) {
      canvas.drawPath(_path(glyph.fill), Paint()..color = color);
    }
    if (glyph.stroke.isNotEmpty) {
      canvas.drawPath(
        _path(glyph.stroke),
        Paint()
          ..color = color
          ..style = PaintingStyle.stroke
          ..strokeWidth = strokeWidth
          ..strokeCap = StrokeCap.round
          ..strokeJoin = StrokeJoin.round,
      );
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(_GlyphPainter old) => old.glyph != glyph || old.color != color || old.strokeWidth != strokeWidth;
}

/// Parses SVG path data (the `d` attribute) into a [Path]. Throws [FormatException] on data it does not understand,
/// so a mistyped icon fails its test instead of drawing nothing.
Path parseSvgPath(String data) {
  final tokens = RegExp(r'[MmLlHhVvCcSsQqTtAaZz]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?').allMatches(data);
  final list = [for (final m in tokens) m.group(0)!];
  final path = Path();
  var i = 0;
  var cmd = '';
  var x = 0.0, y = 0.0, sx = 0.0, sy = 0.0; // current point, subpath start
  var cx = 0.0, cy = 0.0; // last control point (for S / T)
  var lastCmd = '';

  bool isCmd(String t) => RegExp(r'^[A-Za-z]$').hasMatch(t);
  double num() {
    if (i >= list.length || isCmd(list[i])) throw FormatException('number expected in path data', data);
    return double.parse(list[i++]);
  }

  // SVG arc flags may be written without separators ("a8 8 0 0 1 4 4" or "a8 8 0 014 4"): take one digit.
  bool flag() {
    if (i >= list.length) throw FormatException('flag expected in path data', data);
    final t = list[i];
    if (t.length > 1 && (t[0] == '0' || t[0] == '1') && !t.startsWith('0.') && !t.startsWith('1.')) {
      list[i] = t.substring(1);
      return t[0] == '1';
    }
    i++;
    return t == '1';
  }

  while (i < list.length) {
    if (isCmd(list[i])) {
      cmd = list[i++];
    } else if (cmd.isEmpty) {
      throw FormatException('path data must start with a command', data);
    }
    final rel = cmd == cmd.toLowerCase();
    final ox = rel ? x : 0.0, oy = rel ? y : 0.0;
    switch (cmd.toUpperCase()) {
      case 'M':
        x = ox + num();
        y = oy + num();
        path.moveTo(x, y);
        sx = x;
        sy = y;
        cmd = rel ? 'l' : 'L'; // further pairs are line-tos
      case 'L':
        x = ox + num();
        y = oy + num();
        path.lineTo(x, y);
      case 'H':
        x = ox + num();
        path.lineTo(x, y);
      case 'V':
        y = oy + num();
        path.lineTo(x, y);
      case 'C':
        final x1 = ox + num(), y1 = oy + num(), x2 = ox + num(), y2 = oy + num();
        x = ox + num();
        y = oy + num();
        path.cubicTo(x1, y1, x2, y2, x, y);
        cx = x2;
        cy = y2;
      case 'S':
        final reflect = 'CcSs'.contains(lastCmd);
        final x1 = reflect ? 2 * x - cx : x, y1 = reflect ? 2 * y - cy : y;
        final x2 = ox + num(), y2 = oy + num();
        x = ox + num();
        y = oy + num();
        path.cubicTo(x1, y1, x2, y2, x, y);
        cx = x2;
        cy = y2;
      case 'Q':
        final x1 = ox + num(), y1 = oy + num();
        x = ox + num();
        y = oy + num();
        path.quadraticBezierTo(x1, y1, x, y);
        cx = x1;
        cy = y1;
      case 'T':
        final reflect = 'QqTt'.contains(lastCmd);
        final x1 = reflect ? 2 * x - cx : x, y1 = reflect ? 2 * y - cy : y;
        x = ox + num();
        y = oy + num();
        path.quadraticBezierTo(x1, y1, x, y);
        cx = x1;
        cy = y1;
      case 'A':
        final rx = num(), ry = num(), rot = num();
        final large = flag(), sweep = flag();
        x = ox + num();
        y = oy + num();
        path.arcToPoint(
          Offset(x, y),
          radius: Radius.elliptical(rx, ry),
          rotation: rot,
          largeArc: large,
          clockwise: sweep,
        );
      case 'Z':
        path.close();
        x = sx;
        y = sy;
      default:
        throw FormatException('unknown path command $cmd', data);
    }
    lastCmd = cmd;
  }
  return path;
}
