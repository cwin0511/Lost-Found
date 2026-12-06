import 'package:flutter/material.dart';

import '../../core/api_client.dart';

class ClaimsLostScreen extends StatefulWidget {
  final ShiguangApi api;

  const ClaimsLostScreen({super.key, required this.api});

  @override
  State<ClaimsLostScreen> createState() => _ClaimsLostScreenState();
}

class _ClaimsLostScreenState extends State<ClaimsLostScreen> {
  bool _loading = false;
  List<Map<String, dynamic>> _claims = [];
  List<Map<String, dynamic>> _reports = [];

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  Future<void> _refresh() async {
    setState(() => _loading = true);
    try {
      final results = await Future.wait([
        widget.api.listClaims(),
        widget.api.listLostReports(),
      ]);
      if (mounted) {
        setState(() {
          _claims = results[0];
          _reports = results[1];
        });
      }
    } catch (_) {
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _openCreateReportDialog() async {
    final descCtrl = TextEditingController();
    final catCtrl = TextEditingController();

    await showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('登記失物協尋'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: descCtrl,
              maxLines: 3,
              decoration: const InputDecoration(
                labelText: '遺失物描述（顏色、品牌、特徵）',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: catCtrl,
              decoration: const InputDecoration(
                labelText: '類別（選填，例：水壺、耳機、鑰匙）',
                border: OutlineInputBorder(),
              ),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xFF0F766E),
            ),
            onPressed: () async {
              if (descCtrl.text.trim().isEmpty) return;
              await widget.api.createLostReport(
                description: descCtrl.text.trim(),
                category: catCtrl.text.trim().isEmpty ? null : catCtrl.text.trim(),
              );
              if (ctx.mounted) Navigator.pop(ctx);
              await _refresh();
            },
            child: const Text('送出協尋'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final isAdmin = widget.api.config.role == 'admin';

    return DefaultTabController(
      length: 2,
      child: Scaffold(
        backgroundColor: const Color(0xFFF8FAFC),
        appBar: AppBar(
          title: const Text('認領與失物協尋'),
          backgroundColor: Colors.white,
          surfaceTintColor: Colors.white,
          bottom: const TabBar(
            labelColor: Color(0xFF0F766E),
            indicatorColor: Color(0xFF0F766E),
            tabs: [
              Tab(text: '認領進度'),
              Tab(text: '失物協尋'),
            ],
          ),
          actions: [
            IconButton(
              icon: const Icon(Icons.add_circle_outline),
              tooltip: '登記失物協尋',
              onPressed: _openCreateReportDialog,
            ),
          ],
        ),
        body: _loading
            ? const Center(child: CircularProgressIndicator())
            : TabBarView(
                children: [
                  RefreshIndicator(
                    onRefresh: _refresh,
                    child: _claims.isEmpty
                        ? ListView(
                            children: const [
                              SizedBox(height: 120),
                              Center(child: Text('目前沒有認領紀錄')),
                            ],
                          )
                        : ListView.builder(
                            padding: const EdgeInsets.all(14),
                            itemCount: _claims.length,
                            itemBuilder: (ctx, i) {
                              final c = _claims[i];
                              final status = (c['status'] ?? '').toString();
                              final title =
                                  (c['item_subcategory'] ?? c['item_category'] ?? c['item_id'])
                                      .toString();
                              return Card(
                                elevation: 0,
                                color: Colors.white,
                                shape: RoundedRectangleBorder(
                                  borderRadius: BorderRadius.circular(14),
                                  side: const BorderSide(color: Color(0xFFE2E8F0)),
                                ),
                                child: Padding(
                                  padding: const EdgeInsets.all(14),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Row(
                                        children: [
                                          Expanded(
                                            child: Text(
                                              title,
                                              style: const TextStyle(
                                                fontWeight: FontWeight.w700,
                                                fontSize: 16,
                                              ),
                                            ),
                                          ),
                                          Chip(
                                            label: Text(status),
                                            visualDensity: VisualDensity.compact,
                                          ),
                                        ],
                                      ),
                                      if (c['claimant_name'] != null)
                                        Text('申請人：${c['claimant_name']}'),
                                      if (c['admin_note'] != null &&
                                          c['admin_note'].toString().isNotEmpty)
                                        Text('審核備註：${c['admin_note']}'),
                                      if (isAdmin && status == 'pending') ...[
                                        const SizedBox(height: 10),
                                        Row(
                                          children: [
                                            FilledButton(
                                              style: FilledButton.styleFrom(
                                                backgroundColor: const Color(0xFF0F766E),
                                              ),
                                              onPressed: () async {
                                                await widget.api.reviewClaim(
                                                  c['id'] as int,
                                                  'approved',
                                                );
                                                await _refresh();
                                              },
                                              child: const Text('核准'),
                                            ),
                                            const SizedBox(width: 8),
                                            OutlinedButton(
                                              onPressed: () async {
                                                await widget.api.reviewClaim(
                                                  c['id'] as int,
                                                  'rejected',
                                                );
                                                await _refresh();
                                              },
                                              child: const Text('退回'),
                                            ),
                                          ],
                                        ),
                                      ],
                                    ],
                                  ),
                                ),
                              );
                            },
                          ),
                  ),
                  RefreshIndicator(
                    onRefresh: _refresh,
                    child: _reports.isEmpty
                        ? ListView(
                            children: const [
                              SizedBox(height: 120),
                              Center(child: Text('目前沒有失物協尋單，點右上角 + 新增')),
                            ],
                          )
                        : ListView.builder(
                            padding: const EdgeInsets.all(14),
                            itemCount: _reports.length,
                            itemBuilder: (ctx, i) {
                              final r = _reports[i];
                              final matched =
                                  ((r['matched_item_ids'] as List?) ?? []).length;
                              return Card(
                                elevation: 0,
                                color: Colors.white,
                                shape: RoundedRectangleBorder(
                                  borderRadius: BorderRadius.circular(14),
                                  side: const BorderSide(color: Color(0xFFE2E8F0)),
                                ),
                                child: ListTile(
                                  title: Text(
                                    (r['description'] ?? '').toString(),
                                    style: const TextStyle(fontWeight: FontWeight.w700),
                                  ),
                                  subtitle: Text(
                                    '狀態：${r['status']} · 已比對候補：$matched 件',
                                  ),
                                ),
                              );
                            },
                          ),
                  ),
                ],
              ),
      ),
    );
  }
}
