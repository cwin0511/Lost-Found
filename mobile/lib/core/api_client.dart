import 'dart:async';
import 'dart:io';

import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:crypto/crypto.dart';
import 'package:dio/dio.dart';

import 'config.dart';

class PinnedHttpOverrides extends HttpOverrides {
  final String Function() getPinnedSha256;

  PinnedHttpOverrides(this.getPinnedSha256);

  @override
  HttpClient createHttpClient(SecurityContext? context) {
    final client = super.createHttpClient(context);
    client.connectionTimeout = const Duration(seconds: 12);
    client.idleTimeout = const Duration(minutes: 5);
    client.maxConnectionsPerHost = 8;
    client.badCertificateCallback = (X509Certificate cert, String host, int port) {
      final pinned = getPinnedSha256().replaceAll(':', '').toLowerCase();
      if (pinned.isEmpty) return false;
      final actual = sha256.convert(cert.der).toString().toLowerCase();
      return actual == pinned;
    };
    return client;
  }
}

class ShiguangApi {
  final AppConfig config;
  late final Dio _dio;
  String _activeBaseUrl;
  DateTime? _wanStickyUntil;
  DateTime? _lastProbeAt;

  ShiguangApi(this.config) : _activeBaseUrl = config.wanUrl {
    _dio = Dio(
      BaseOptions(
        connectTimeout: const Duration(seconds: 10),
        receiveTimeout: const Duration(seconds: 25),
        sendTimeout: const Duration(seconds: 30),
        headers: {
          'Accept': 'application/json',
          'Accept-Encoding': 'gzip',
          'ngrok-skip-browser-warning': '1',
        },
      ),
    );
  }

  String get activeBaseUrl => _activeBaseUrl;

  Map<String, String> get imageHeaders => {
        if (config.accessToken.isNotEmpty)
          'Authorization': 'Bearer ${config.accessToken}',
        'ngrok-skip-browser-warning': '1',
      };

  String itemPhotoUrl(String itemId, {String file = 'thumb.jpg'}) {
    return '$_activeBaseUrl/api/items/$itemId/$file';
  }

  Future<bool> _isCellularOnly() async {
    try {
      final results = await Connectivity().checkConnectivity();
      final hasLan = results.contains(ConnectivityResult.wifi) ||
          results.contains(ConnectivityResult.ethernet);
      final hasMobile = results.contains(ConnectivityResult.mobile);
      return hasMobile && !hasLan;
    } catch (_) {
      return false;
    }
  }

  Future<String> resolveBaseUrl({bool forceProbe = false}) async {
    final now = DateTime.now();
    if (!forceProbe &&
        _lastProbeAt != null &&
        now.difference(_lastProbeAt!) < const Duration(seconds: 45)) {
      return _activeBaseUrl;
    }

    // 4G/5G cellular only: skip LAN probe in 0 ms
    if (await _isCellularOnly()) {
      _activeBaseUrl = config.wanUrl;
      _wanStickyUntil = now.add(const Duration(minutes: 10));
      _lastProbeAt = now;
      return _activeBaseUrl;
    }

    if (!forceProbe &&
        _wanStickyUntil != null &&
        now.isBefore(_wanStickyUntil!)) {
      _activeBaseUrl = config.wanUrl;
      _lastProbeAt = now;
      return _activeBaseUrl;
    }

    // Quick LAN probe (1.2s connect timeout)
    if (config.lanUrl.isNotEmpty) {
      try {
        final probeDio = Dio(
          BaseOptions(
            connectTimeout: const Duration(milliseconds: 1200),
            receiveTimeout: const Duration(milliseconds: 1500),
          ),
        );
        final resp = await probeDio.get('${config.lanUrl}/api/health');
        if (resp.statusCode == 200) {
          _activeBaseUrl = config.lanUrl;
          _wanStickyUntil = null;
          _lastProbeAt = now;
          return _activeBaseUrl;
        }
      } catch (_) {
        // Fallback to WAN
      }
    }

    _activeBaseUrl = config.wanUrl;
    _wanStickyUntil = now.add(const Duration(minutes: 10));
    _lastProbeAt = now;
    return _activeBaseUrl;
  }

  Future<Response<T>> _request<T>(
    String method,
    String path, {
    Object? data,
    Map<String, dynamic>? queryParameters,
    bool retryAuth = true,
  }) async {
    final base = await resolveBaseUrl();
    final url = '$base/$path';
    final opts = Options(
      method: method,
      headers: {
        if (config.accessToken.isNotEmpty)
          'Authorization': 'Bearer ${config.accessToken}',
      },
    );

    try {
      return await _dio.request<T>(
        url,
        data: data,
        queryParameters: queryParameters,
        options: opts,
      );
    } on DioException catch (e) {
      if (e.response?.statusCode == 401 &&
          retryAuth &&
          config.refreshToken.isNotEmpty) {
        final refreshed = await _tryRefresh();
        if (refreshed) {
          return _request<T>(
            method,
            path,
            data: data,
            queryParameters: queryParameters,
            retryAuth: false,
          );
        }
      }
      // If LAN failed mid-request, failover to WAN once
      if (base == config.lanUrl && config.wanUrl.isNotEmpty) {
        _activeBaseUrl = config.wanUrl;
        _wanStickyUntil = DateTime.now().add(const Duration(minutes: 10));
        return await _dio.request<T>(
          '${config.wanUrl}/$path',
          data: data,
          queryParameters: queryParameters,
          options: opts,
        );
      }
      rethrow;
    }
  }

  Future<bool> _tryRefresh() async {
    try {
      final resp = await _dio.post(
        '$_activeBaseUrl/api/auth/refresh',
        data: {'refresh_token': config.refreshToken},
      );
      final d = resp.data as Map<String, dynamic>;
      await config.saveSession(
        accessToken: d['access_token'] as String,
        refreshToken: d['refresh_token'] as String,
        role: (d['role'] ?? config.role).toString(),
        displayName: (d['display_name'] ?? config.displayName).toString(),
      );
      return true;
    } catch (_) {
      return false;
    }
  }

  Future<Map<String, dynamic>> login(String username, String password) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/auth/login',
      data: {'username': username.trim(), 'password': password},
      retryAuth: false,
    );
    final d = resp.data!;
    await config.saveSession(
      accessToken: d['access_token'] as String,
      refreshToken: d['refresh_token'] as String,
      role: (d['role'] ?? 'owner').toString(),
      displayName: (d['display_name'] ?? username).toString(),
      username: username.trim(),
    );
    return d;
  }

  Future<void> logout() async {
    try {
      if (config.refreshToken.isNotEmpty) {
        await _request(
          'POST',
          'api/auth/logout',
          data: {'refresh_token': config.refreshToken},
          retryAuth: false,
        );
      }
    } catch (_) {}
    await config.clearSession();
  }

  Future<List<Map<String, dynamic>>> getLocations() async {
    final resp = await _request<Map<String, dynamic>>('GET', 'api/locations');
    final raw = (resp.data?['locations'] as List?) ?? [];
    return raw.cast<Map<String, dynamic>>();
  }

  Future<Map<String, dynamic>> listItems({String? status, int limit = 30}) async {
    final resp = await _request<Map<String, dynamic>>(
      'GET',
      'api/items',
      queryParameters: {
        if (status != null) 'status': status,
        'limit': limit,
      },
    );
    return resp.data ?? {'items': [], 'total': 0};
  }

  Future<Map<String, dynamic>> createItem() async {
    final resp = await _request<Map<String, dynamic>>('POST', 'api/items');
    return resp.data!;
  }

  Future<void> uploadFramesParallel({
    required String itemId,
    required List<File> files,
    String session = 'initial',
    void Function(int completed, int total)? onProgress,
  }) async {
    int done = 0;
    await Future.wait(
      List.generate(files.length, (i) async {
        final file = files[i];
        final form = FormData.fromMap({
          'file': await MultipartFile.fromFile(
            file.path,
            filename: 'frame_${i.toString().padLeft(3, '0')}.jpg',
          ),
        });
        await _request(
          'PUT',
          'api/items/$itemId/frames/$i',
          queryParameters: {'session': session},
          data: form,
        );
        done++;
        onProgress?.call(done, files.length);
      }),
    );
  }

  Future<Map<String, dynamic>> submitItem({
    required String itemId,
    required int locationId,
    String? storageSlot,
    String? notes,
  }) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/items/$itemId/submit',
      data: {
        'found_at': DateTime.now().toUtc().toIso8601String(),
        'location_id': locationId,
        if (storageSlot != null && storageSlot.trim().isNotEmpty)
          'storage_slot': storageSlot.trim(),
        if (notes != null && notes.trim().isNotEmpty) 'notes': notes.trim(),
      },
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> getItemStatus(String itemId) async {
    final resp = await _request<Map<String, dynamic>>(
      'GET',
      'api/items/$itemId/status',
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> search({
    String? query,
    String? category,
    String? color,
    int? locationId,
  }) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/search',
      data: {
        if (query != null && query.trim().isNotEmpty) 'query': query.trim(),
        if (category != null) 'category': category,
        if (color != null) 'color': color,
        if (locationId != null) 'location_id': locationId,
      },
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> searchImage(File file, {String? query}) async {
    final form = FormData.fromMap({
      'file': await MultipartFile.fromFile(file.path, filename: 'search.jpg'),
      if (query != null && query.trim().isNotEmpty) 'query': query.trim(),
    });
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/search/image',
      data: form,
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> answerNarrowing(
    String sessionId,
    String attribute,
    String answer,
  ) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/search/$sessionId/answer',
      data: {'attribute': attribute, 'answer': answer},
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> backNarrowing(String sessionId) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/search/$sessionId/back',
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> submitClaim(
    String itemId,
    Map<String, String> answers,
  ) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/claims',
      data: {'item_id': itemId, 'answers': answers},
    );
    return resp.data!;
  }

  Future<List<Map<String, dynamic>>> listClaims() async {
    final resp = await _request<Map<String, dynamic>>('GET', 'api/claims');
    return ((resp.data?['claims'] as List?) ?? []).cast<Map<String, dynamic>>();
  }

  Future<void> reviewClaim(int claimId, String decision, {String? note}) async {
    await _request(
      'POST',
      'api/claims/$claimId/review',
      data: {
        'decision': decision,
        if (note != null && note.isNotEmpty) 'admin_note': note,
      },
    );
  }

  Future<List<Map<String, dynamic>>> listLostReports() async {
    final resp = await _request<Map<String, dynamic>>('GET', 'api/lost-reports');
    return ((resp.data?['lost_reports'] as List?) ?? [])
        .cast<Map<String, dynamic>>();
  }

  Future<Map<String, dynamic>> createLostReport({
    required String description,
    String? category,
    int? locationId,
  }) async {
    final resp = await _request<Map<String, dynamic>>(
      'POST',
      'api/lost-reports',
      data: {
        'description': description.trim(),
        if (category != null && category.isNotEmpty) 'category': category,
        if (locationId != null) 'location_id': locationId,
      },
    );
    return resp.data!;
  }

  Future<Map<String, dynamic>> listNotifications() async {
    final resp = await _request<Map<String, dynamic>>('GET', 'api/notifications');
    return resp.data ?? {'unread_count': 0, 'notifications': []};
  }

  Future<void> markNotificationRead(int id) async {
    await _request('POST', 'api/notifications/$id/read');
  }
}
