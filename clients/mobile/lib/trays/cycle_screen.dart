import 'package:material_ui/material_ui.dart';

import '../auth/auth_controller.dart';
import '../core/api_client.dart';
import '../core/format.dart';
import '../rent/rental_repository.dart';
import '../theme.dart';
import '../variety/variety_models.dart';
import '../variety/variety_sheet.dart';
import '../widgets/flow_card.dart';
import '../widgets/notice.dart';
import 'camera_history_screen.dart';
import 'condition.dart';
import 'mini_chart.dart';
import 'room_reading.dart';
import 'tray_models.dart';
import 'tray_repository.dart';
import 'trays_tab.dart' show StageBar;

enum _Metric {
  temperature('Nhiệt độ', '°C', AppColors.sporeDeep),
  humidity('Độ ẩm', '%', Color(0xFF2F6F8F)),
  soil('Độ ẩm đất', '%', AppColors.moss);

  const _Metric(this.label, this.unit, this.color);

  final String label;
  final String unit;
  final Color color;

  String value(Reading? reading) => switch (this) {
        temperature => formatTemp(reading?.temperature),
        humidity => formatHumidity(reading?.humidity),
        soil => formatHumidity(reading?.soilMoisture),
      };

  double? point(ChartPoint point) => switch (this) {
        temperature => point.temp,
        humidity => point.hum,
        soil => point.soil,
      };
}

/// Chi tiết một khay: tiến độ, nhật ký, số đo hiện tại, biểu đồ 24 giờ và ảnh camera đúng khu vực khay đang thuê.
/// Màn này nằm trên Navigator nên nhận [auth] trực tiếp (không đứng dưới AuthScope của HomeShell chắc chắn).
class CycleScreen extends StatefulWidget {
  const CycleScreen(
      {super.key,
      required this.cycleId,
      required this.trayCode,
      required this.roomId,
      required this.roomName,
      required this.auth});

  final String cycleId;
  final String trayCode;
  final String roomId;
  final String roomName;
  final AuthController auth;

  @override
  State<CycleScreen> createState() => _CycleScreenState();
}

class _CycleScreenState extends State<CycleScreen> {
  late final TrayRepository _repo = TrayRepository(widget.auth.api);
  Cycle? _cycle;
  Object? _cycleError;
  List<ChartPoint>? _chart;
  _Metric _metric = _Metric.temperature;
  Object? _chartError;
  CameraImage? _image;
  Object? _imageError;
  bool _refreshing = false;
  bool _savingVariety = false;
  Object? _varietyError;
  int _generation = 0;

  @override
  void initState() {
    super.initState();
    _loadAll();
  }

  Future<void> _loadAll() async {
    if (_refreshing) return;
    setState(() {
      _refreshing = true;
      _cycleError = null;
    });
    await Future.wait([_loadCycle(), _loadChart(), _loadImage()]);
    if (mounted) {
      setState(() {
        _refreshing = false;
        _generation++;
      });
    }
  }

  Widget _roomBody(Cycle? c, LatestReading? data, Object? error) {
    final range = c?.varietyRange;
    final a = assess(data, range, DateTime.now());
    final values = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final metric in _Metric.values)
          Semantics(
            selected: _metric == metric,
            child: TextButton(
              key: ValueKey('metric-${metric.name}'),
              onPressed: () => setState(() => _metric = metric),
              style: TextButton.styleFrom(
                foregroundColor: AppColors.ink,
                padding:
                    const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(10)),
                backgroundColor: _metric == metric ? AppColors.sporeSoft : null,
              ),
              child: Row(
                children: [
                  Expanded(
                      child:
                          Text(metric.label, style: AppStyles.supportingText)),
                  const SizedBox(width: 8),
                  Flexible(
                      child: Text(metric.value(data?.reading),
                          textAlign: TextAlign.end,
                          style: const TextStyle(fontWeight: FontWeight.w700))),
                ],
              ),
            ),
          ),
      ],
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (data?.reading == null) values,
        RoomReadingView(data: data, error: error, values: values),
        if (a != null && range != null) ...[
          ConditionTiles(assessment: a, reading: data?.reading, range: range),
          EnvironmentNotice(assessment: a),
        ],
        if (c != null && range == null && c.varietyStatus != 'NONE')
          const Padding(
            padding: EdgeInsets.only(top: 8),
            child: Text(
                'Giống này chưa có khoảng nhiệt độ, độ ẩm chuẩn nên chưa đánh giá được.',
                key: Key('no-range-hint'),
                style: TextStyle(color: AppColors.mute, fontSize: 13)),
          ),
        if (c != null && c.varietyStatus == 'NONE')
          const Padding(
            padding: EdgeInsets.only(top: 8),
            child: Text('Chọn giống để xem số đo có phù hợp không.',
                key: Key('no-variety-hint'),
                style: TextStyle(color: AppColors.mute, fontSize: 13)),
          ),
      ],
    );
  }

  Future<void> _pickVariety() async {
    final c = _cycle;
    if (c == null || _savingVariety) return;
    final choice = await showVarietySheet(context,
        repo: RentalRepository(widget.auth.api), currentName: c.variety);
    if (choice == null || choice.isNone || !mounted) return;
    setState(() {
      _savingVariety = true;
      _varietyError = null;
    });
    try {
      final u = await _repo.setVariety(c.id, choice);
      if (!mounted) return;
      setState(() {
        _cycle = c.copyWithVariety(
            variety: u.variety,
            status: u.varietyStatus,
            rejectReason: u.varietyRejectReason,
            range: u.varietyRange);
        _savingVariety = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _varietyError = e;
        _savingVariety = false;
      });
    }
  }

  Future<void> _loadCycle() async {
    try {
      final c = await _repo.cycle(widget.cycleId);
      if (mounted) setState(() => _cycle = c);
    } catch (e) {
      if (mounted) setState(() => _cycleError = e);
    }
  }

  Future<void> _loadChart() async {
    try {
      final c = await _repo.chart(widget.roomId);
      if (mounted) {
        setState(() {
          _chart = c;
          _chartError = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _chartError = e);
    }
  }

  Future<void> _loadImage() async {
    try {
      final i = await _repo.cameraForCycle(widget.roomId, widget.cycleId);
      if (mounted) {
        setState(() {
          _image = i;
          _imageError = null;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _image = null;
          _imageError = e;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = _cycle;
    final varietyStatus = c == null ? '' : varietyStatusText(c.varietyStatus);
    final varietyName = c?.variety ?? 'Chưa chọn';
    return Scaffold(
      body: SafeArea(
          child: RefreshIndicator(
        onRefresh: _loadAll,
        child: ListView(
          padding: const EdgeInsets.all(20),
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: FilledButton.tonalIcon(
                onPressed: () => Navigator.of(context).maybePop(),
                style: FilledButton.styleFrom(
                  backgroundColor: AppColors.sporeSoft,
                  foregroundColor: AppColors.sporeDeep,
                  shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(14)),
                ),
                icon: const Icon(Icons.chevron_left, size: 18),
                label: const Text('Quay lại'),
              ),
            ),
            const SizedBox(height: 8),
            Text('Khay ${widget.trayCode}', style: AppStyles.pageTitle),
            const SizedBox(height: 4),
            Wrap(
              spacing: 5,
              children: [
                if (c != null)
                  Text(
                      varietyStatus.isEmpty
                          ? varietyName
                          : '$varietyName ($varietyStatus)',
                      style: AppStyles.supportingText),
                Text(c == null ? widget.roomName : '· ${widget.roomName}',
                    style: AppStyles.supportingText),
              ],
            ),
            const SizedBox(height: 16),
            if (c == null && _cycleError != null) ...[
              Notice(
                  'Không tải được thông tin khay. ${describeError(_cycleError!)}',
                  tone: NoticeTone.error),
              const SizedBox(height: 12),
              OutlinedButton(onPressed: _loadAll, child: const Text('Thử lại')),
            ] else if (c == null)
              const Padding(
                  padding: EdgeInsets.all(24),
                  child: Center(child: CircularProgressIndicator()))
            else
              FlowCard(
                  color: AppColors.sporeSoft,
                  child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: _Progress(
                          cycle: c,
                          saving: _savingVariety,
                          error: _varietyError,
                          onPickVariety: _pickVariety))),
            const SizedBox(height: 16),
            _Section(title: 'Môi trường phòng', children: [
              LatestReadingBuilder(
                key: ValueKey('r-${widget.roomId}-$_generation'),
                roomId: widget.roomId,
                builder: (context, data, error) => _roomBody(c, data, error),
              ),
            ]),
            const SizedBox(height: 16),
            _Section(title: 'Số đo 24 giờ', children: _chartBody()),
            const SizedBox(height: 16),
            _Section(title: 'Ảnh khu vực khay', children: [
              ..._cameraBody(),
              OutlinedButton(
                onPressed: () => Navigator.of(context).push<void>(
                  MaterialPageRoute(
                    builder: (_) => CameraHistoryScreen(
                      repository: _repo,
                      roomId: widget.roomId,
                      cycleId: widget.cycleId,
                    ),
                  ),
                ),
                child: const Text('Xem lịch sử ảnh'),
              ),
            ]),
            if (c != null && c.logs.isNotEmpty) ...[
              const SizedBox(height: 16),
              _Section(title: 'Nhật ký tiến độ', children: [
                for (final l in c.logs.reversed) _LogLine(log: l)
              ]),
            ],
          ],
        ),
      )),
    );
  }

  List<Widget> _chartBody() {
    return [
      _selectedChart(),
      if (_metric == _Metric.soil)
        const Padding(
          padding: EdgeInsets.only(top: 6),
          child: Text(
            'Thông số này được trích từ 1 khay của phòng, chỉ mang giá trị xấp xỉ cho khay của bạn.',
            style: TextStyle(color: AppColors.mute, fontSize: 12),
          ),
        ),
    ];
  }

  Widget _selectedChart() {
    final chart = _chart;
    if (_chartError case final error?) {
      return Text('Không tải được biểu đồ. ${describeError(error)}',
          key: const Key('chart-state'),
          style: const TextStyle(color: AppColors.mute));
    }
    if (chart == null) {
      return const Text('Đang tải biểu đồ…',
          key: Key('chart-state'), style: TextStyle(color: AppColors.mute));
    }
    if (chart.isEmpty) {
      return const Text('Chưa có số liệu trong 24 giờ qua.',
          key: Key('chart-state'), style: TextStyle(color: AppColors.mute));
    }
    final values = <double?>[];
    const window = Duration(minutes: 5);
    for (var i = 0; i < chart.length; i++) {
      if (i > 0) {
        final gap = chart[i].t.difference(chart[i - 1].t);
        for (var missing = window; missing < gap; missing += window) {
          values.add(null);
        }
      }
      values.add(_metric.point(chart[i]));
    }
    final isTemp = _metric == _Metric.temperature;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        MiniChart(
          key: ValueKey('chart-${_metric.name}'),
          title: _metric.label,
          values: values,
          unit: _metric.unit,
          color: _metric.color,
          fractionDigits: isTemp ? 1 : 0,
          minSpan: isTemp ? 2 : 5,
        ),
        if (values.any((value) => value != null)) ...[
          const SizedBox(height: 6),
          Row(children: [
            Expanded(
                child: Text(formatVietnamTime(chart.first.t.toIso8601String()),
                    style: AppStyles.supportingText.copyWith(fontSize: 12))),
            const SizedBox(width: 8),
            Expanded(
                child: Text(formatVietnamTime(chart.last.t.toIso8601String()),
                    textAlign: TextAlign.end,
                    style: AppStyles.supportingText.copyWith(fontSize: 12))),
          ]),
        ],
      ],
    );
  }

  List<Widget> _cameraBody() {
    final img = _image;
    if (img != null) {
      return [
        ClipRRect(
          borderRadius: BorderRadius.circular(8),
          child: Image.memory(
            img.bytes,
            key: const Key('camera-image'),
            width: double.infinity,
            fit: BoxFit.cover,
            gaplessPlayback: true,
            semanticLabel: 'Ảnh camera khu vực khay ${widget.trayCode}',
            errorBuilder: (_, __, ___) => const Padding(
                padding: EdgeInsets.all(16),
                child: Text('Không hiển thị được ảnh này.')),
          ),
        ),
        if (img.capturedAt != null)
          Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text('Chụp lúc ${formatVietnamTime(img.capturedAt!)}',
                  style: const TextStyle(color: AppColors.mute, fontSize: 13))),
      ];
    }
    final e = _imageError;
    if (e == null) {
      return [
        const Text('Đang tải ảnh…',
            key: Key('camera-state'), style: TextStyle(color: AppColors.mute))
      ];
    }
    final text = e is ApiException && e.code == 'NO_SNAPSHOT'
        ? 'Camera chưa gửi ảnh nào.'
        : 'Không tải được ảnh. ${describeError(e)}';
    return [
      Text(text,
          key: const Key('camera-state'),
          style: const TextStyle(color: AppColors.mute))
    ];
  }
}

class _Section extends StatelessWidget {
  const _Section({required this.title, required this.children});

  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => FlowCard(
      child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(title, style: AppStyles.sectionTitle),
              const SizedBox(height: 8),
              ...children
            ],
          )));
}

class _Progress extends StatelessWidget {
  const _Progress(
      {required this.cycle,
      required this.saving,
      required this.error,
      required this.onPickVariety});

  final Cycle cycle;
  final bool saving;
  final Object? error;
  final VoidCallback onPickVariety;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(stageText(cycle.stage),
            key: const Key('cycle-stage'),
            style: const TextStyle(
                fontSize: 22,
                fontWeight: FontWeight.w700,
                color: AppColors.sporeDeep)),
        const SizedBox(height: 8),
        StageBar(index: stageIndex(cycle.stage)),
        const SizedBox(height: 12),
        if (cycle.varietyStatus == 'PENDING')
          const Padding(
              padding: EdgeInsets.only(top: 6),
              child: Notice(
                  'Giống này ngoài danh mục, đang chờ nhân viên duyệt. Khay chưa sang giai đoạn tiếp theo cho đến khi được duyệt.',
                  tone: NoticeTone.info)),
        if (cycle.varietyStatus == 'REJECTED')
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Notice(
                'Giống "${cycle.variety}" bị từ chối${cycle.varietyRejectReason == null ? '' : ': ${cycle.varietyRejectReason}'}. Hãy chọn giống khác trong danh mục.',
                tone: NoticeTone.error),
          ),
        if (error != null)
          Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Notice('Không lưu được giống. ${describeError(error!)}',
                  tone: NoticeTone.error)),
        if (cycle.canChangeVariety)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 6),
            child: Align(
              alignment: Alignment.centerLeft,
              child: OutlinedButton.icon(
                key: const Key('change-variety'),
                onPressed: saving ? null : onPickVariety,
                icon: saving
                    ? const SizedBox(
                        height: 16,
                        width: 16,
                        child: CircularProgressIndicator(strokeWidth: 2))
                    : const Icon(Icons.eco_outlined),
                label: Text(cycle.variety == null ? 'Chọn giống' : 'Đổi giống'),
              ),
            ),
          ),
        _Line('Bắt đầu', formatDate(cycle.startDate)),
        _Line(
            'Dự kiến thu hoạch',
            cycle.expectedHarvestDate == null
                ? 'Chưa có'
                : formatDate(cycle.expectedHarvestDate!)),
        _Line('Thuê đến hết', formatDate(cycle.rentalEndDate)),
        if (cycle.rentalExpired)
          const Padding(
              padding: EdgeInsets.only(top: 8),
              child: Notice('Đơn thuê đã hết hạn. Nhân viên sẽ xử lý khay này.',
                  tone: NoticeTone.info)),
        if (cycle.note != null && cycle.note!.isNotEmpty)
          _Line('Ghi chú', cycle.note!),
      ],
    );
  }
}

class _Line extends StatelessWidget {
  const _Line(this.label, this.value);

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 2),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Expanded(child: Text(label, style: AppStyles.supportingText)),
          const SizedBox(width: 8),
          Expanded(
              child: Text(value,
                  textAlign: TextAlign.end,
                  style: const TextStyle(fontWeight: FontWeight.w600))),
        ]),
      );
}

class _LogLine extends StatelessWidget {
  const _LogLine({required this.log});

  final CycleLog log;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(
              log.fromStage == null
                  ? stageText(log.toStage)
                  : '${stageText(log.fromStage!)} → ${stageText(log.toStage)}',
              style: const TextStyle(fontWeight: FontWeight.w600)),
          Text(formatVietnamTime(log.createdAt),
              style: const TextStyle(color: AppColors.mute, fontSize: 13)),
          if (log.note != null && log.note!.isNotEmpty) Text(log.note!),
        ]),
      );
}
