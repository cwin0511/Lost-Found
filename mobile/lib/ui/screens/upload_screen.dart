import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../../core/api_client.dart';
import '../widgets/processing_orbital_card.dart';

class UploadScreen extends StatefulWidget {
  final ShiguangApi api;

  const UploadScreen({super.key, required this.api});

  @override
  State<UploadScreen> createState() => _UploadScreenState();
}

class _UploadScreenState extends State<UploadScreen> {
  final _picker = ImagePicker();
  final _slotCtrl = TextEditingController();
  final _notesCtrl = TextEditingController();

  final List<File> _photos = [];
  List<Map<String, dynamic>> _locations = [];
  int? _selectedLocationId;

  bool _isProcessing = false;
  double? _progress;
  String _processingSubtitle = '';
  String? _doneMessage;

  @override
  void initState() {
    super.initState();
    _loadLocations();
  }

  @override
  void dispose() {
    _slotCtrl.dispose();
    _notesCtrl.dispose();
    super.dispose();
  }

  Future<void> _loadLocations() async {
    try {
      final tree = await widget.api.getLocations();
      final flat = <Map<String, dynamic>>[];
      void walk(List<dynamic> nodes, String prefix) {
        for (final n in nodes) {
          final m = n as Map<String, dynamic>;
          final name = prefix.isEmpty ? '${m['name']}' : '$prefix / ${m['name']}';
          flat.add({'id': m['id'], 'name': name});
          final children = (m['children'] as List?) ?? [];
          if (children.isNotEmpty) walk(children, name);
        }
      }

      walk(tree, '');
      if (mounted) {
        setState(() {
          _locations = flat;
          if (flat.isNotEmpty) {
            _selectedLocationId = flat.first['id'] as int;
          }
        });
      }
    } catch (_) {}
  }

  Future<void> _addPhoto(ImageSource source) async {
    if (source == ImageSource.gallery) {
      final picked = await _picker.pickMultiImage(
        maxWidth: 1600,
        maxHeight: 1600,
        imageQuality: 84,
      );
      if (picked.isNotEmpty && mounted) {
        setState(() {
          _photos.addAll(picked.map((x) => File(x.path)));
        });
      }
    } else {
      final picked = await _picker.pickImage(
        source: ImageSource.camera,
        maxWidth: 1600,
        maxHeight: 1600,
        imageQuality: 84,
      );
      if (picked != null && mounted) {
        setState(() => _photos.add(File(picked.path)));
      }
    }
  }

  Future<void> _submit() async {
    if (_photos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('請至少拍攝或選取 1 張照片')),
      );
      return;
    }
    if (_selectedLocationId == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('請選擇拾獲地點')),
      );
      return;
    }

    setState(() {
      _isProcessing = true;
      _doneMessage = null;
      _progress = 0.05;
      _processingSubtitle = '建立物品紀錄並壓縮照片中...';
    });

    try {
      final created = await widget.api.createItem();
      final itemId = created['id'].toString();

      await widget.api.uploadFramesParallel(
        itemId: itemId,
        files: _photos,
        onProgress: (done, total) {
          if (!mounted) return;
          setState(() {
            _progress = 0.1 + 0.45 * (done / total);
            _processingSubtitle = '並行高速上傳照片（$done / $total）';
          });
        },
      );

      if (mounted) {
        setState(() {
          _progress = 0.6;
          _processingSubtitle = 'AI 正在去背、辨識類別與外觀特徵...';
        });
      }

      await widget.api.submitItem(
        itemId: itemId,
        locationId: _selectedLocationId!,
        storageSlot: _slotCtrl.text,
        notes: _notesCtrl.text,
      );

      // Poll backend processing status up to 90s
      for (int i = 0; i < 45; i++) {
        await Future.delayed(const Duration(seconds: 2));
        if (!mounted) return;
        final st = await widget.api.getItemStatus(itemId);
        final itemStatus = (st['item_status'] ?? '').toString();
        final job = st['job'] as Map<String, dynamic>?;
        final jobProg = (job?['progress'] as num?)?.toDouble();

        setState(() {
          if (jobProg != null) {
            _progress = 0.6 + 0.4 * (jobProg / 100.0);
          } else {
            _progress = null;
          }
          _processingSubtitle = 'AI 視覺分析階段：${job?['step'] ?? itemStatus}';
        });

        if (itemStatus == 'available' || itemStatus == 'needs_retake') {
          setState(() {
            _isProcessing = false;
            _doneMessage = itemStatus == 'available'
                ? '物品已完成建檔並上架！'
                : '物品已上傳（建議補拍更清楚的角度）';
            _photos.clear();
            _slotCtrl.clear();
            _notesCtrl.clear();
          });
          return;
        }
      }

      if (mounted) {
        setState(() {
          _isProcessing = false;
          _doneMessage = '照片已送出，後端 AI 持續處理中，稍後將自動上架。';
          _photos.clear();
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() => _isProcessing = false);
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('上傳失敗，請檢查網路後重試')),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: Text(_isProcessing ? '正在處理' : '拍失物建檔'),
        backgroundColor: Colors.white,
        surfaceTintColor: Colors.white,
      ),
      body: _isProcessing
          ? Center(
              child: Padding(
                padding: const EdgeInsets.all(24),
                child: ProcessingOrbitalCard(
                  subtitle: _processingSubtitle,
                  progress: _progress,
                ),
              ),
            )
          : ListView(
              padding: const EdgeInsets.all(16),
              children: [
                if (_doneMessage != null)
                  Container(
                    margin: const EdgeInsets.only(bottom: 14),
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: const Color(0xFFECFDF5),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: const Color(0xFF6EE7B7)),
                    ),
                    child: Text(
                      _doneMessage!,
                      style: const TextStyle(
                        color: Color(0xFF065F46),
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                Row(
                  children: [
                    Expanded(
                      child: FilledButton.icon(
                        style: FilledButton.styleFrom(
                          backgroundColor: const Color(0xFF0F766E),
                          padding: const EdgeInsets.symmetric(vertical: 14),
                        ),
                        onPressed: () => _addPhoto(ImageSource.camera),
                        icon: const Icon(Icons.camera_alt_outlined),
                        label: const Text('拍照'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: OutlinedButton.icon(
                        style: OutlinedButton.styleFrom(
                          padding: const EdgeInsets.symmetric(vertical: 14),
                        ),
                        onPressed: () => _addPhoto(ImageSource.gallery),
                        icon: const Icon(Icons.photo_library_outlined),
                        label: const Text('從相簿選取'),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 14),
                if (_photos.isNotEmpty)
                  SizedBox(
                    height: 112,
                    child: ListView.separated(
                      scrollDirection: Axis.horizontal,
                      itemCount: _photos.length,
                      separatorBuilder: (_, __) => const SizedBox(width: 10),
                      itemBuilder: (ctx, i) => Stack(
                        children: [
                          ClipRRect(
                            borderRadius: BorderRadius.circular(12),
                            child: Image.file(
                              _photos[i],
                              width: 112,
                              height: 112,
                              fit: BoxFit.cover,
                            ),
                          ),
                          Positioned(
                            top: 4,
                            right: 4,
                            child: GestureDetector(
                              onTap: () => setState(() => _photos.removeAt(i)),
                              child: Container(
                                padding: const EdgeInsets.all(3),
                                decoration: const BoxDecoration(
                                  color: Colors.black54,
                                  shape: BoxShape.circle,
                                ),
                                child: const Icon(
                                  Icons.close,
                                  size: 16,
                                  color: Colors.white,
                                ),
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                const SizedBox(height: 16),
                DropdownButtonFormField<int>(
                  value: _selectedLocationId,
                  decoration: const InputDecoration(
                    labelText: '拾獲地點',
                    border: OutlineInputBorder(),
                    filled: true,
                    fillColor: Colors.white,
                  ),
                  items: _locations
                      .map(
                        (loc) => DropdownMenuItem<int>(
                          value: loc['id'] as int,
                          child: Text(loc['name'].toString()),
                        ),
                      )
                      .toList(),
                  onChanged: (v) => setState(() => _selectedLocationId = v),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _slotCtrl,
                  decoration: const InputDecoration(
                    labelText: '保管櫃號（選填）',
                    border: OutlineInputBorder(),
                    filled: true,
                    fillColor: Colors.white,
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _notesCtrl,
                  maxLines: 2,
                  decoration: const InputDecoration(
                    labelText: '備註說明（選填）',
                    border: OutlineInputBorder(),
                    filled: true,
                    fillColor: Colors.white,
                  ),
                ),
                const SizedBox(height: 20),
                FilledButton(
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF0F766E),
                    padding: const EdgeInsets.symmetric(vertical: 16),
                  ),
                  onPressed: _submit,
                  child: Text(
                    '上傳並交由 AI 建檔（已選 ${_photos.length} 張）',
                    style: const TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ],
            ),
    );
  }
}
