import 'dart:io';

import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../../core/api_client.dart';

class SearchScreen extends StatefulWidget {
  final ShiguangApi api;

  const SearchScreen({super.key, required this.api});

  @override
  State<SearchScreen> createState() => _SearchScreenState();
}

class _SearchScreenState extends State<SearchScreen> {
  final _queryCtrl = TextEditingController();
  final _picker = ImagePicker();

  bool _loading = false;
  String? _sessionId;
  bool _canBack = false;
  Map<String, dynamic>? _nextQuestion;
  List<Map<String, dynamic>> _items = [];
  String? _statusMsg;

  @override
  void initState() {
    super.initState();
    _loadRecent();
  }

  @override
  void dispose() {
    _queryCtrl.dispose();
    super.dispose();
  }

  Future<void> _loadRecent() async {
    setState(() {
      _loading = true;
      _statusMsg = null;
    });
    try {
      final res = await widget.api.listItems(status: 'available', limit: 30);
      final list = ((res['items'] as List?) ?? []).cast<Map<String, dynamic>>();
      setState(() {
        _items = list;
        _sessionId = null;
        _nextQuestion = null;
        _canBack = false;
      });
    } catch (_) {
      setState(() => _statusMsg = '無法載入最新失物，請下拉重試');
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _runTextSearch() async {
    final q = _queryCtrl.text.trim();
    if (q.isEmpty) {
      await _loadRecent();
      return;
    }
    setState(() {
      _loading = true;
      _statusMsg = null;
    });
    try {
      final res = await widget.api.search(query: q);
      _applySearchResponse(res);
    } catch (_) {
      setState(() => _statusMsg = '搜尋失敗，請稍後再試');
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _runImageSearch(ImageSource source) async {
    final picked = await _picker.pickImage(
      source: source,
      maxWidth: 1600,
      maxHeight: 1600,
      imageQuality: 84,
    );
    if (picked == null) return;
    setState(() {
      _loading = true;
      _statusMsg = null;
    });
    try {
      final res = await widget.api.searchImage(
        File(picked.path),
        query: _queryCtrl.text.trim(),
      );
      _applySearchResponse(res);
    } catch (_) {
      setState(() => _statusMsg = '以圖搜物失敗，請確認網路狀態');
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  void _applySearchResponse(Map<String, dynamic> res) {
    setState(() {
      _sessionId = res['session_id']?.toString();
      _items = ((res['items'] as List?) ?? []).cast<Map<String, dynamic>>();
      _nextQuestion = res['next_question'] as Map<String, dynamic>?;
      _canBack = res['can_back'] == true;
    });
  }

  Future<void> _answerQuestion(String attr, String ans) async {
    if (_sessionId == null) return;
    setState(() => _loading = true);
    try {
      final res = await widget.api.answerNarrowing(_sessionId!, attr, ans);
      _applySearchResponse(res);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _goBack() async {
    if (_sessionId == null) return;
    setState(() => _loading = true);
    try {
      final res = await widget.api.backNarrowing(_sessionId!);
      _applySearchResponse(res);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  void _openItemDetail(Map<String, dynamic> item) {
    final id = item['id'].toString();
    final title = [
      item['category']?.toString() ?? '',
      item['subcategory']?.toString() ?? '',
    ].where((s) => s.isNotEmpty).join(' · ');
    final colors = ((item['colors'] as List?) ?? []).join('、');
    final loc = (item['location_name'] ?? '').toString();
    final caption = (item['caption'] ?? '').toString();
    final detailCtrl = TextEditingController();
    final contactCtrl = TextEditingController();

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(
          20,
          16,
          20,
          MediaQuery.of(ctx).viewInsets.bottom + 24,
        ),
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              ClipRRect(
                borderRadius: BorderRadius.circular(14),
                child: AspectRatio(
                  aspectRatio: 16 / 10,
                  child: CachedNetworkImage(
                    imageUrl: widget.api.itemPhotoUrl(id, file: 'photo.png'),
                    httpHeaders: widget.api.imageHeaders,
                    fit: BoxFit.cover,
                    errorWidget: (_, __, ___) => CachedNetworkImage(
                      imageUrl: widget.api.itemPhotoUrl(id),
                      httpHeaders: widget.api.imageHeaders,
                      fit: BoxFit.cover,
                      errorWidget: (_, __, ___) => Container(
                        color: const Color(0xFFE2E8F0),
                        child: const Icon(Icons.image_not_supported, size: 42),
                      ),
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 14),
              Text(
                title.isEmpty ? '待認領物品' : title,
                style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 6),
              if (loc.isNotEmpty) Text('拾獲地點：$loc'),
              if (colors.isNotEmpty) Text('顏色特徵：$colors'),
              if (caption.isNotEmpty) ...[
                const SizedBox(height: 6),
                Text(
                  caption,
                  style: const TextStyle(color: Color(0xFF475569)),
                ),
              ],
              const Divider(height: 24),
              const Text(
                '申請認領',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: detailCtrl,
                decoration: const InputDecoration(
                  labelText: '請描述物品專屬特徵（例：吊飾、刮痕、內容物）',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: contactCtrl,
                decoration: const InputDecoration(
                  labelText: '聯絡方式（電話或分機）',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 14),
              FilledButton(
                style: FilledButton.styleFrom(
                  backgroundColor: const Color(0xFF0F766E),
                  padding: const EdgeInsets.symmetric(vertical: 14),
                ),
                onPressed: () async {
                  if (detailCtrl.text.trim().isEmpty) return;
                  try {
                    await widget.api.submitClaim(id, {
                      'feature_proof': detailCtrl.text.trim(),
                      'contact': contactCtrl.text.trim(),
                    });
                    if (ctx.mounted) Navigator.pop(ctx);
                    if (mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(content: Text('已送出認領申請，請靜候管理員審核')),
                      );
                    }
                  } catch (_) {
                    if (mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(content: Text('送出認領失敗，請稍後再試')),
                      );
                    }
                  }
                },
                child: const Text('送出認領申請'),
              ),
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: const Text('拾光 · 找失物'),
        backgroundColor: Colors.white,
        surfaceTintColor: Colors.white,
        actions: [
          IconButton(
            icon: const Icon(Icons.photo_camera_outlined),
            tooltip: '拍照以圖搜物',
            onPressed: () => _runImageSearch(ImageSource.camera),
          ),
          IconButton(
            icon: const Icon(Icons.photo_library_outlined),
            tooltip: '相簿以圖搜物',
            onPressed: () => _runImageSearch(ImageSource.gallery),
          ),
        ],
      ),
      body: Column(
        children: [
          Container(
            color: Colors.white,
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
            child: Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _queryCtrl,
                    onSubmitted: (_) => _runTextSearch(),
                    decoration: InputDecoration(
                      hintText: '輸入關鍵字，例如：黑色水壺、藍芽耳機...',
                      prefixIcon: const Icon(Icons.search),
                      filled: true,
                      fillColor: const Color(0xFFF1F5F9),
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(12),
                        borderSide: BorderSide.none,
                      ),
                      contentPadding: const EdgeInsets.symmetric(vertical: 0),
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                FilledButton(
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF0F766E),
                    padding: const EdgeInsets.symmetric(
                      horizontal: 16,
                      vertical: 14,
                    ),
                  ),
                  onPressed: _loading ? null : _runTextSearch,
                  child: const Text('搜尋'),
                ),
              ],
            ),
          ),
          if (_nextQuestion != null)
            Container(
              width: double.infinity,
              color: const Color(0xFFF0FDFA),
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          _nextQuestion!['question']?.toString() ?? '進一步篩選',
                          style: const TextStyle(
                            fontWeight: FontWeight.w700,
                            color: Color(0xFF0F766E),
                          ),
                        ),
                      ),
                      if (_canBack)
                        TextButton(
                          onPressed: _goBack,
                          child: const Text('上一步'),
                        ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  Wrap(
                    spacing: 8,
                    runSpacing: 6,
                    children: ((_nextQuestion!['options'] as List?) ?? [])
                        .map(
                          (opt) => ActionChip(
                            label: Text(opt.toString()),
                            onPressed: () => _answerQuestion(
                              _nextQuestion!['attribute'].toString(),
                              opt.toString(),
                            ),
                          ),
                        )
                        .toList(),
                  ),
                ],
              ),
            ),
          Expanded(
            child: RefreshIndicator(
              onRefresh: _loadRecent,
              child: _loading
                  ? const Center(child: CircularProgressIndicator())
                  : _statusMsg != null
                      ? Center(child: Text(_statusMsg!))
                      : _items.isEmpty
                          ? const Center(child: Text('目前沒有符合的失物資料'))
                          : GridView.builder(
                              padding: const EdgeInsets.all(14),
                              gridDelegate:
                                  const SliverGridDelegateWithFixedCrossAxisCount(
                                crossAxisCount: 2,
                                childAspectRatio: 0.78,
                                crossAxisSpacing: 12,
                                mainAxisSpacing: 12,
                              ),
                              itemCount: _items.length,
                              itemBuilder: (ctx, idx) {
                                final item = _items[idx];
                                final id = item['id'].toString();
                                final label = (item['subcategory'] ??
                                        item['category'] ??
                                        '待認領物品')
                                    .toString();
                                final loc =
                                    (item['location_name'] ?? '').toString();
                                return InkWell(
                                  borderRadius: BorderRadius.circular(14),
                                  onTap: () => _openItemDetail(item),
                                  child: Card(
                                    elevation: 0,
                                    color: Colors.white,
                                    shape: RoundedRectangleBorder(
                                      borderRadius: BorderRadius.circular(14),
                                      side: const BorderSide(
                                          color: Color(0xFFE2E8F0)),
                                    ),
                                    clipBehavior: Clip.antiAlias,
                                    child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.stretch,
                                      children: [
                                        Expanded(
                                          child: CachedNetworkImage(
                                            imageUrl:
                                                widget.api.itemPhotoUrl(id),
                                            httpHeaders:
                                                widget.api.imageHeaders,
                                            fit: BoxFit.cover,
                                            placeholder: (_, __) => Container(
                                              color: const Color(0xFFF1F5F9),
                                            ),
                                            errorWidget: (_, __, ___) =>
                                                Container(
                                              color: const Color(0xFFF1F5F9),
                                              child: const Icon(
                                                Icons.inventory_2_outlined,
                                                color: Color(0xFF94A3B8),
                                              ),
                                            ),
                                          ),
                                        ),
                                        Padding(
                                          padding: const EdgeInsets.all(10),
                                          child: Column(
                                            crossAxisAlignment:
                                                CrossAxisAlignment.start,
                                            children: [
                                              Text(
                                                label,
                                                maxLines: 1,
                                                overflow: TextOverflow.ellipsis,
                                                style: const TextStyle(
                                                  fontWeight: FontWeight.w700,
                                                  fontSize: 14,
                                                ),
                                              ),
                                              const SizedBox(height: 2),
                                              Text(
                                                loc.isEmpty ? '已登錄' : loc,
                                                maxLines: 1,
                                                overflow: TextOverflow.ellipsis,
                                                style: const TextStyle(
                                                  fontSize: 12,
                                                  color: Color(0xFF64748B),
                                                ),
                                              ),
                                            ],
                                          ),
                                        ),
                                      ],
                                    ),
                                  ),
                                );
                              },
                            ),
            ),
          ),
        ],
      ),
    );
  }
}
