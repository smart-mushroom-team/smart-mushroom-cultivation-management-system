import 'package:material_ui/material_ui.dart';

import '../core/api_client.dart';
import '../core/format.dart';
import 'tray_repository.dart';

class CameraHistoryScreen extends StatefulWidget {
  const CameraHistoryScreen({
    super.key,
    required this.repository,
    required this.roomId,
    required this.cycleId,
  });

  final TrayRepository repository;
  final String roomId;
  final String cycleId;

  @override
  State<CameraHistoryScreen> createState() => _CameraHistoryScreenState();
}

class _CameraHistoryScreenState extends State<CameraHistoryScreen> {
  int _page = 1;
  late Future<CameraHistory> _history = _load(1);

  Future<CameraHistory> _load(int page) =>
      widget.repository.cameraHistory(widget.roomId, widget.cycleId, page);

  void _openPage(int page) => setState(() {
        _page = page;
        _history = _load(page);
      });

  void _openImage(CameraSnapshot snapshot) {
    final image = widget.repository
        .cameraSnapshot(widget.roomId, widget.cycleId, snapshot.id);
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(formatVietnamTime(snapshot.capturedAt)),
        content: FutureBuilder(
          future: image,
          builder: (context, state) {
            if (state.hasError) return Text(describeError(state.error!));
            final bytes = state.data;
            if (bytes == null) return const LinearProgressIndicator();
            return Image.memory(bytes,
                semanticLabel: 'Ảnh khu vực khay',
                errorBuilder: (_, __, ___) =>
                    const Text('Không hiển thị được ảnh này.'));
          },
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Đóng')),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Lịch sử ảnh khu vực khay')),
        body: FutureBuilder<CameraHistory>(
          future: _history,
          builder: (context, state) {
            if (state.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator());
            }
            if (state.hasError) {
              return ListView(padding: const EdgeInsets.all(16), children: [
                Text('Không tải được lịch sử. ${describeError(state.error!)}'),
                TextButton(
                    onPressed: () => _openPage(_page),
                    child: const Text('Thử lại')),
              ]);
            }
            final history = state.data!;
            if (_page > history.totalPages) {
              return Center(
                  child: TextButton(
                onPressed: () => _openPage(1),
                child: const Text('Ảnh đã hết hạn. Về trang đầu'),
              ));
            }
            return ListView(
              padding: const EdgeInsets.all(16),
              children: [
                Text(
                    'Hiển thị ảnh từ khi đơn thuê có hiệu lực. Ảnh được lưu trong ${history.retentionHours} giờ.'),
                if (history.items.isEmpty)
                  const ListTile(
                      title: Text('Chưa có ảnh trong thời hạn lưu.')),
                for (final item in history.items)
                  ListTile(
                    leading: const Icon(Icons.image_outlined),
                    title: Text(formatVietnamTime(item.capturedAt)),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => _openImage(item),
                  ),
                if (history.totalPages > 1)
                  Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        TextButton(
                            onPressed:
                                _page > 1 ? () => _openPage(_page - 1) : null,
                            child: const Text('Trước')),
                        Text('$_page/${history.totalPages}'),
                        TextButton(
                            onPressed: _page < history.totalPages
                                ? () => _openPage(_page + 1)
                                : null,
                            child: const Text('Sau')),
                      ]),
              ],
            );
          },
        ),
      );
}
