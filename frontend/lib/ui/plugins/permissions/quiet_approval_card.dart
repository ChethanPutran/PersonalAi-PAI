import 'package:flutter/material.dart';

import '../../../plugins/permissions/permission_models.dart';
import '../../theme/theme.dart';
import '../../widgets/pai/pai.dart';
import 'approval_words.dart';

/// The approval inside the conversation (the Assistant board, quiet look): a tinted card with what will run, the
/// command or file it runs on, why PAI asks, and Approve once / Deny. A request that allows more than one run
/// (this session, always, the agent's tools) also offers "More choices…", the full approval dialog; approving more
/// than once is only ever chosen there.
class QuietApprovalCard extends StatefulWidget {
  const QuietApprovalCard({
    super.key,
    required this.request,
    required this.onApproveOnce,
    required this.onDeny,
    required this.onMore,
  });

  final ConfirmationRequest request;
  final Future<void> Function() onApproveOnce;
  final Future<void> Function() onDeny;
  final VoidCallback onMore;

  @override
  State<QuietApprovalCard> createState() => _QuietApprovalCardState();
}

class _QuietApprovalCardState extends State<QuietApprovalCard> {
  bool _busy = false;
  String? _error;

  Future<void> _run(Future<void> Function() op) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await op();
    } on ConfirmationException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final r = widget.request;
    final warn = p.amber;
    final subject = approvalSubject(r);
    final note = approvalNote(r) ?? (r.reason?.trim().isEmpty ?? true ? null : r.reason);
    return Semantics(
      container: true,
      label: 'Approval needed',
      child: Container(
        key: const Key('chat-approval'),
        padding: const EdgeInsets.fromLTRB(14, 14, 16, 14),
        decoration: BoxDecoration(
          color: Color.alphaBlend(warn.withValues(alpha: d.isDark ? 0.14 : 0.10), d.raised),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: warn.withValues(alpha: 0.38)),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: 28,
              height: 28,
              decoration: BoxDecoration(color: const Color(0xFFB45309), borderRadius: BorderRadius.circular(7)),
              alignment: Alignment.center,
              child: PaiIcon(approvalGlyph(r.capability), size: 15, color: Colors.white, strokeWidth: 2),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    approvalQuestion(r),
                    key: const Key('chat-approval-question'),
                    style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                  if (subject != null) ...[
                    const SizedBox(height: 4),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
                      decoration: BoxDecoration(
                        color: Color.alphaBlend(d.field, d.raised),
                        borderRadius: BorderRadius.circular(5),
                      ),
                      child: Text(subject, style: PaiText.mono(size: 12.5, color: p.strong)),
                    ),
                  ],
                  if (note != null) ...[
                    const SizedBox(height: 5),
                    Text(note, style: TextStyle(fontSize: 12.5, height: 1.4, color: p.muted)),
                  ],
                  if (r.untrustedInputs.isNotEmpty) ...[
                    const SizedBox(height: 5),
                    Text(
                      '${untrustedWarning(r)} Check it before you approve.',
                      key: const Key('chat-approval-untrusted'),
                      style: TextStyle(fontSize: 12.5, height: 1.4, fontWeight: FontWeight.w500, color: warn),
                    ),
                  ],
                  if (_error != null) ...[
                    const SizedBox(height: 5),
                    Text(_error!, style: TextStyle(fontSize: 12.5, color: p.red)),
                  ],
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      Opacity(
                        opacity: _busy ? 0.5 : 1,
                        child: PaiPillButton(
                          key: const Key('chat-approve-once'),
                          label: r.places.isEmpty ? 'Approve once' : 'Allow',
                          height: 30,
                          radius: 7,
                          onPressed: _busy ? null : () => _run(widget.onApproveOnce),
                        ),
                      ),
                      _DenyButton(onPressed: _busy ? null : () => _run(widget.onDeny)),
                      if (!r.allowsOnly || r.places.length > 1)
                        PaiLink(
                          r.places.isEmpty ? 'More choices…' : 'Choose…',
                          key: const Key('chat-approval-more'),
                          onTap: widget.onMore,
                          size: 12.5,
                        ),
                    ],
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _DenyButton extends StatelessWidget {
  const _DenyButton({required this.onPressed});
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Material(
      color: d.raised,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(7),
        side: BorderSide(color: d.hairlineStrong),
      ),
      child: InkWell(
        key: const Key('chat-deny'),
        onTap: onPressed,
        borderRadius: BorderRadius.circular(7),
        child: SizedBox(
          height: 30,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14),
            child: Center(
              widthFactor: 1,
              child: Text(
                'Deny',
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: context.pai.strong),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
