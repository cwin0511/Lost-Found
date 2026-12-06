import 'package:flutter/material.dart';

import '../../core/api_client.dart';
import 'claims_lost_screen.dart';
import 'search_screen.dart';
import 'upload_screen.dart';

class HomeShell extends StatefulWidget {
  final ShiguangApi api;
  final VoidCallback onLoggedOut;

  const HomeShell({
    super.key,
    required this.api,
    required this.onLoggedOut,
  });

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _tab = 0;

  @override
  Widget build(BuildContext context) {
    final pages = [
      SearchScreen(api: widget.api),
      UploadScreen(api: widget.api),
      ClaimsLostScreen(api: widget.api),
      _SettingsNotificationsTab(
        api: widget.api,
        onLoggedOut: widget.onLoggedOut,
      ),
    ];

    return Scaffold(
      body: IndexedStack(index: _tab, children: pages),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) => setState(() => _tab = i),
        destinations: const [
          NavigationDestination(
            icon: Icon(Icons.search_outlined),
            selectedIcon: Icon(Icons.search),
            label: '找失物',
          ),
          NavigationDestination(
            icon: Icon(Icons.add_a_photo_outlined),
            selectedIcon: Icon(Icons.add_a_photo),
            label: '建檔',
          ),
          NavigationDestination(
            icon: Icon(Icons.assignment_outlined),
            selectedIcon: Icon(Icons.assignment),
            label: '認領/協尋',
          ),
          NavigationDestination(
            icon: Icon(Icons.notifications_outlined),
            selectedIcon: Icon(Icons.notifications),
            label: '通知與設定',
          ),
        ],
      ),
    );
  }
}

class _SettingsNotificationsTab extends StatefulWidget {
  final ShiguangApi api;
  final VoidCallback onLoggedOut;

  const _SettingsNotificationsTab({
    required this.api,
    required this.onLoggedOut,
  });

  @override
  State<_SettingsNotificationsTab> createState() =>
      _SettingsNotificationsTabState();
}

class _SettingsNotificationsTabState extends State<_SettingsNotificationsTab> {
  List<Map<String, dynamic>> _notifications = [];
  bool _loading = false;

  @override
  void initState() {
    super.initState();
    _loadNotifications();
  }

  Future<void> _loadNotifications() async {
    setState(() => _loading = true);
    try {
      final res = await widget.api.listNotifications();
      if (mounted) {
        setState(() {
          _notifications = ((res['notifications'] as List?) ?? [])
              .cast<Map<String, dynamic>>();
        });
      }
    } catch (_) {
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cfg = widget.api.config;

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: const Text('通知與設定'),
        backgroundColor: Colors.white,
        surfaceTintColor: Colors.white,
      ),
      body: RefreshIndicator(
        onRefresh: _loadNotifications,
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            Card(
              elevation: 0,
              color: Colors.white,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(14),
                side: const BorderSide(color: Color(0xFFE2E8F0)),
              ),
              child: ListTile(
                leading: const CircleAvatar(
                  backgroundColor: Color(0xFFCCFBF1),
                  child: Icon(Icons.person, color: Color(0xFF0F766E)),
                ),
                title: Text(
                  cfg.displayName.isNotEmpty ? cfg.displayName : cfg.username,
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                subtitle: Text('角色：${cfg.role} · 連線：${widget.api.activeBaseUrl}'),
                trailing: TextButton(
                  onPressed: () async {
                    await widget.api.logout();
                    widget.onLoggedOut();
                  },
                  child: const Text('登出'),
                ),
              ),
            ),
            const SizedBox(height: 16),
            const Text(
              '系統通知',
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            if (_loading)
              const Padding(
                padding: EdgeInsets.all(24),
                child: Center(child: CircularProgressIndicator()),
              )
            else if (_notifications.isEmpty)
              const Card(
                elevation: 0,
                color: Colors.white,
                child: Padding(
                  padding: EdgeInsets.all(20),
                  child: Text('目前沒有通知訊息'),
                ),
              )
            else
              ..._notifications.map((n) {
                final read = n['read'] == true;
                return Card(
                  elevation: 0,
                  color: read ? Colors.white : const Color(0xFFF0FDFA),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                    side: const BorderSide(color: Color(0xFFE2E8F0)),
                  ),
                  child: ListTile(
                    title: Text(
                      (n['title'] ?? '系統通知').toString(),
                      style: TextStyle(
                        fontWeight: read ? FontWeight.w500 : FontWeight.w700,
                      ),
                    ),
                    subtitle: Text((n['body'] ?? '').toString()),
                    trailing: read
                        ? null
                        : TextButton(
                            onPressed: () async {
                              await widget.api.markNotificationRead(n['id'] as int);
                              await _loadNotifications();
                            },
                            child: const Text('已讀'),
                          ),
                  ),
                );
              }),
          ],
        ),
      ),
    );
  }
}
