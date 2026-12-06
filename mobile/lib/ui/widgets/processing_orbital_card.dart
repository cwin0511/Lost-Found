import 'dart:math' as math;
import 'package:flutter/material.dart';

class ProcessingOrbitalCard extends StatefulWidget {
  final String subtitle;
  final double? progress; // 0.0 - 1.0, null for indeterminate AI mode

  const ProcessingOrbitalCard({
    super.key,
    required this.subtitle,
    this.progress,
  });

  @override
  State<ProcessingOrbitalCard> createState() => _ProcessingOrbitalCardState();
}

class _ProcessingOrbitalCardState extends State<ProcessingOrbitalCard>
    with TickerProviderStateMixin {
  late final AnimationController _spinCtrl;
  late final AnimationController _pulseCtrl;

  @override
  void initState() {
    super.initState();
    _spinCtrl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1450),
    )..repeat();
    _pulseCtrl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1200),
    )..repeat(reverse: true);
  }

  @override
  void dispose() {
    _spinCtrl.dispose();
    _pulseCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final pct = widget.progress != null
        ? '${(widget.progress!.clamp(0.0, 1.0) * 100).round()}%'
        : 'AI';

    return Card(
      elevation: 0,
      color: const Color(0xFFF0FDFA),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: const BorderSide(color: Color(0xFF99F6E4)),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            AnimatedBuilder(
              animation: Listenable.merge([_spinCtrl, _pulseCtrl]),
              builder: (context, _) {
                final dotCount = ((_spinCtrl.value * 3).floor() % 3) + 1;
                final dots = '.' * dotCount;
                return Column(
                  children: [
                    SizedBox(
                      width: 112,
                      height: 112,
                      child: Stack(
                        alignment: Alignment.center,
                        children: [
                          CustomPaint(
                            size: const Size(112, 112),
                            painter: _OrbitalPainter(
                              angle: _spinCtrl.value * 2 * math.pi,
                              pulse: _pulseCtrl.value,
                            ),
                          ),
                          Text(
                            pct,
                            style: const TextStyle(
                              fontSize: 20,
                              fontWeight: FontWeight.w800,
                              color: Color(0xFF0F766E),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),
                    Text(
                      '正在處理$dots',
                      style: const TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.w800,
                        color: Color(0xFF0F172A),
                      ),
                    ),
                  ],
                );
              },
            ),
            const SizedBox(height: 8),
            Text(
              widget.subtitle,
              textAlign: TextAlign.center,
              style: const TextStyle(
                fontSize: 14,
                color: Color(0xFF475569),
              ),
            ),
            const SizedBox(height: 16),
            ClipRRect(
              borderRadius: BorderRadius.circular(8),
              child: LinearProgressIndicator(
                value: widget.progress,
                minHeight: 7,
                backgroundColor: const Color(0xFFCCFBF1),
                valueColor:
                    const AlwaysStoppedAnimation<Color>(Color(0xFF0F766E)),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _OrbitalPainter extends CustomPainter {
  final double angle;
  final double pulse;

  _OrbitalPainter({required this.angle, required this.pulse});

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    final haloRadius = size.width * (0.42 + pulse * 0.06);
    final haloPaint = Paint()
      ..color = Color.fromRGBO(20, 184, 166, 0.16 * (1 - pulse * 0.5))
      ..style = PaintingStyle.fill;
    canvas.drawCircle(center, haloRadius, haloPaint);

    final trackPaint = Paint()
      ..color = const Color(0xFFCCFBF1)
      ..strokeWidth = 6
      ..style = PaintingStyle.stroke;
    canvas.drawCircle(center, size.width * 0.36, trackPaint);

    final outerRect = Rect.fromCircle(center: center, radius: size.width * 0.36);
    final arc1 = Paint()
      ..color = const Color(0xFF0F766E)
      ..strokeWidth = 6
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    canvas.drawArc(outerRect, angle, math.pi * 0.78, false, arc1);

    final innerRect = Rect.fromCircle(center: center, radius: size.width * 0.27);
    final arc2 = Paint()
      ..color = const Color(0xFF14B8A6)
      ..strokeWidth = 4
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    canvas.drawArc(innerRect, -angle * 1.35, math.pi * 0.65, false, arc2);
  }

  @override
  bool shouldRepaint(covariant _OrbitalPainter oldDelegate) =>
      oldDelegate.angle != angle || oldDelegate.pulse != pulse;
}
