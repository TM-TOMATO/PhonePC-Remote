# PhonePC Remote - Android 앱

**PhonePC Remote** 모바일 클라이언트의 안드로이드 네이티브 앱입니다. `web/`의 화면을 앱 안에 넣고 WebView로 보여주며, 카메라 권한, 화면 회전, 진동, 앱 업데이트를 네이티브 코드가 처리합니다.

---

## 📱 주요 사양
- **Application ID**: `com.phonepc.remote`
- **Min SDK**: `API 24 (Android 7.0)`
- **Target SDK**: `API 34 (Android 14)`
- **버전**: `app/src/main/AndroidManifest.xml`의 `versionCode`, `versionName`
- **권한**:
  - `INTERNET`, `ACCESS_NETWORK_STATE`, `ACCESS_WIFI_STATE`: PC와의 WebSocket/HTTP 연결
  - `CAMERA`: PC 화면의 QR 코드 스캔
  - `MODIFY_AUDIO_SETTINGS`: PC 사운드 재생
  - `WAKE_LOCK`: 조작 중 화면 꺼짐 방지
  - `VIBRATE`: 햅틱 터치 피드백
  - `REQUEST_INSTALL_PACKAGES`: 앱 안에서 새 버전 APK 설치

이 앱은 GitHub Releases의 APK로만 배포합니다. 앱이 APK를 직접 받아 스스로 업데이트하는 방식은 구글 플레이 정책에 맞지 않고 Target SDK도 플레이 스토어의 현재 요구보다 낮으므로, 이 상태로는 스토어에 올릴 수 없습니다.

---

## 🚀 빌드 방법

지원하는 빌드 방법은 프로젝트 폴더의 `build_apk.ps1` 하나입니다. 어느 폴더에서 실행해도 됩니다.
```powershell
powershell -ExecutionPolicy Bypass -File .\build_apk.ps1
```
- `web/`을 `app/src/main/assets/web/`에 복사한 뒤 빌드합니다. `assets/web/`은 자동으로 덮어쓰는 사본이므로 화면은 `web/`에서만 수정하세요.
- 서명 검증까지 끝난 뒤에만 `PhonePC_Remote_v<버전>.apk`를 프로젝트 폴더와 `web/`에 저장하고 이전 버전의 APK를 지웁니다. 중간에 실패하면 기존 APK는 그대로 남습니다.
- 버전은 `AndroidManifest.xml`에서만 읽습니다. 배포할 때마다 `versionCode`를 올려야 앱이 업데이트를 설치합니다.

**필요한 도구**: Android SDK(`build-tools/34.0.0`, `platforms/android-34`), JDK 17, Python

| 환경 변수 | 용도 | 지정하지 않으면 |
|---|---|---|
| `ANDROID_SDK_ROOT` | Android SDK 폴더 | `C:\Users\user\android-sdk` |
| `JAVA_HOME` | JDK 폴더 | `C:\Program Files\Java\jdk-17` |
| `PHONEPC_KEYSTORE` | 서명 키스토어 파일 | `debug.keystore` (경고 표시) |
| `PHONEPC_KEYSTORE_PASS` | 키스토어 비밀번호 | `PHONEPC_KEYSTORE`를 지정했다면 필수 |
| `PHONEPC_KEY_ALIAS` | 키 별칭 | 키가 하나뿐이면 생략 가능 |

### 서명 키
- 저장소의 `debug.keystore`는 비밀번호까지 공개되어 있어, 누구나 이 앱의 업데이트로 설치되는 APK를 만들 수 있습니다. 배포에는 저장소 밖에 보관하는 비공개 키를 쓰는 것이 안전합니다.
- 다만 다른 키로 서명한 APK는 이미 설치된 앱 위에 설치되지 않습니다. 앱을 지우고 다시 설치하면 저장된 컴퓨터 목록도 사라집니다. 기존 사용자의 업데이트를 유지하려면 `apksigner rotate`로 이전 키와 새 키를 잇는 서명 이력(lineage)을 만들어 두 키로 함께 서명해야 하며, `build_apk.ps1`은 이 과정을 아직 지원하지 않습니다.
- 키스토어를 찾지 못하면 빌드가 실패합니다. 새 키를 자동으로 만들지 않습니다.

### Android Studio
`android/` 폴더를 열어 코드를 보거나 고칠 때만 쓰세요. Gradle Wrapper는 포함되어 있지 않고, Gradle 빌드는 `web/`을 복사하지 않습니다. Gradle로 만든 APK는 서명 키가 달라 배포된 앱 위에 설치되지 않습니다.
