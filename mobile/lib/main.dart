import 'dart:io';

import 'package:flutter/material.dart';

import 'core/api_client.dart';
import 'core/config.dart';
import 'ui/screens/home_shell.dart';
import 'ui/screens/login_pair_screen.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final config = await AppConfig.load();
  HttpOverrides.global = PinnedHttpOverrides(() => config.certSha256);
  final api = ShiguangApi(config);
  runApp(ShiguangApp(api: api));
}

class ShiguangApp extends StatefulWidget {
  final ShiguangApi api;

  const ShiguangApp({super.key, required this.api});

  @override
  State<ShiguangApp> createState() => _ShiguangAppState();
}

class _ShiguangAppState extends State<ShiguangApp> {
  late bool _loggedIn;

  @override
  void initState() {
    super.initState();
    _loggedIn = widget.api.config.isLoggedIn;
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '拾光 Lost&Found',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xFF0F766E),
          brightness: Brightness.light,
        ),
      ),
      home: _loggedIn
          ? HomeShell(
              api: widget.api,
              onLoggedOut: () => setState(() => _loggedIn = false),
            )
          : LoginPairScreen(
              api: widget.api,
              onLoggedIn: () => setState(() => _loggedIn = true),
            ),
    );
  }
}
