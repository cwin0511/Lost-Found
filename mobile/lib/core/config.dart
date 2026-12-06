import 'dart:convert';
import 'package:shared_preferences/shared_preferences.dart';

class AppDefaults {
  static const String lanUrl = 'https://192.168.31.39:8443';
  static const String wanUrl = 'https://maternity-amiss-country.ngrok-free.dev';
  static const String certSha256 =
      '0fe80eaf875fce231478c0d6cb187f2d8307dd7e1bb0021788f698e42bc5ea9e';
}

class AppConfig {
  final SharedPreferences _prefs;

  AppConfig._(this._prefs);

  static Future<AppConfig> load() async {
    final prefs = await SharedPreferences.getInstance();
    return AppConfig._(prefs);
  }

  String get lanUrl => _prefs.getString('lan_url') ?? AppDefaults.lanUrl;
  String get wanUrl => _prefs.getString('wan_url') ?? AppDefaults.wanUrl;
  String get certSha256 =>
      (_prefs.getString('cert_sha256') ?? AppDefaults.certSha256).toLowerCase();

  String get accessToken => _prefs.getString('access_token') ?? '';
  String get refreshToken => _prefs.getString('refresh_token') ?? '';
  String get role => _prefs.getString('role') ?? 'owner';
  String get displayName => _prefs.getString('display_name') ?? '';
  String get username => _prefs.getString('username') ?? '';

  bool get isLoggedIn => accessToken.isNotEmpty;

  Future<void> saveEndpoints({
    required String lan,
    required String wan,
    String? sha256,
  }) async {
    await _prefs.setString('lan_url', lan.trim().replaceAll(RegExp(r'/+$'), ''));
    await _prefs.setString('wan_url', wan.trim().replaceAll(RegExp(r'/+$'), ''));
    if (sha256 != null && sha256.trim().isNotEmpty) {
      await _prefs.setString('cert_sha256', sha256.trim().toLowerCase());
    }
  }

  Future<bool> applyPairingPayload(String raw) async {
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) return false;
      final lan = (decoded['lan'] ?? '').toString().trim();
      final wan = (decoded['wan'] ?? '').toString().trim();
      final sha = (decoded['sha256'] ?? '').toString().trim();
      if (lan.isEmpty && wan.isEmpty) return false;
      await saveEndpoints(
        lan: lan.isNotEmpty ? lan : lanUrl,
        wan: wan.isNotEmpty ? wan : wanUrl,
        sha256: sha.isNotEmpty ? sha : null,
      );
      return true;
    } catch (_) {
      return false;
    }
  }

  Future<void> saveSession({
    required String accessToken,
    required String refreshToken,
    required String role,
    required String displayName,
    String? username,
  }) async {
    await _prefs.setString('access_token', accessToken);
    await _prefs.setString('refresh_token', refreshToken);
    await _prefs.setString('role', role);
    await _prefs.setString('display_name', displayName);
    if (username != null) {
      await _prefs.setString('username', username);
    }
  }

  Future<void> clearSession() async {
    await _prefs.remove('access_token');
    await _prefs.remove('refresh_token');
    await _prefs.remove('role');
    await _prefs.remove('display_name');
  }
}
