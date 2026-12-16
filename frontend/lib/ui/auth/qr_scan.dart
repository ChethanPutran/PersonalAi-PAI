import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// Reads one QR code and returns its text, or null when the person cancels. A seam so tests need no camera.
typedef QrScanner = Future<String?> Function(BuildContext context);

/// Whether this platform has a camera scanner (phones and tablets: Android, iOS). Desktop and the web do not offer
/// "Scan QR code".
bool get qrScanSupported =>
    !kIsWeb && (defaultTargetPlatform == TargetPlatform.android || defaultTargetPlatform == TargetPlatform.iOS);

/// The real scanner: a full-screen camera page that closes on the first code it reads. The camera permission is
/// asked by the scanner when it starts (the manifest and Info.plist already declare it); refused = an explanation
/// and Cancel.
Future<String?> scanQrCode(BuildContext context) =>
    Navigator.of(context).push<String>(MaterialPageRoute<String>(builder: (_) => const QrScanPage()));

/// The camera view with a frame and Cancel. Returns the first non-empty code's text.
class QrScanPage extends StatefulWidget {
  const QrScanPage({super.key});

  @override
  State<QrScanPage> createState() => _QrScanPageState();
}

class _QrScanPageState extends State<QrScanPage> {
  final _controller = MobileScannerController(formats: const [BarcodeFormat.qrCode]);
  bool _done = false;

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  void _onDetect(BarcodeCapture capture) {
    if (_done) return;
    for (final b in capture.barcodes) {
      final text = b.rawValue?.trim();
      if (text != null && text.isNotEmpty) {
        _done = true;
        Navigator.of(context).pop(text);
        return;
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      body: Stack(
        fit: StackFit.expand,
        children: [
          MobileScanner(
            controller: _controller,
            onDetect: _onDetect,
            errorBuilder: (context, error) => _ScanProblem(
              error.errorCode == MobileScannerErrorCode.permissionDenied
                  ? 'PAI may not use the camera. Allow it in the system settings, or type the address instead.'
                  : 'The camera could not start. Type the address instead.',
            ),
          ),
          Center(
            child: Container(
              width: 240,
              height: 240,
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(20),
                border: Border.all(color: Colors.white.withValues(alpha: 0.9), width: 2),
              ),
            ),
          ),
          SafeArea(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(20, 12, 20, 24),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Text(
                    'Point the camera at the code on your other device',
                    textAlign: TextAlign.center,
                    style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w600),
                  ),
                  const Spacer(),
                  SizedBox(
                    height: 48,
                    child: PaiPillButton(
                      key: const Key('qr-scan-cancel'),
                      label: 'Cancel',
                      filled: false,
                      expand: true,
                      height: 48,
                      onPressed: () => Navigator.of(context).pop(),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _ScanProblem extends StatelessWidget {
  const _ScanProblem(this.message);
  final String message;

  @override
  Widget build(BuildContext context) => ColoredBox(
    color: Colors.black,
    child: Center(
      child: Padding(
        padding: const EdgeInsets.all(32),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            PaiIcon(PaiGlyphs.camera, size: 32, color: Colors.white70),
            const SizedBox(height: 12),
            Text(
              message,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Colors.white, fontSize: 15, height: 1.4),
            ),
          ],
        ),
      ),
    ),
  );
}

/// The "Scan QR code" button on the phone server picker (board PhoneServerPicker).
class QuietScanButton extends StatelessWidget {
  const QuietScanButton({super.key, required this.onPressed});
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Material(
      color: d.raised,
      borderRadius: BorderRadius.circular(14),
      child: InkWell(
        onTap: onPressed,
        borderRadius: BorderRadius.circular(14),
        child: Container(
          height: 52,
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: d.hairline),
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              PaiIcon(PaiGlyphs.scan, size: 18, color: p.strong),
              const SizedBox(width: 8),
              Text(
                'Scan QR code',
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w500, color: p.strong),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
