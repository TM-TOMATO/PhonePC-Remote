# 주소 중계 서버 (rendezvous)

PhonePC Remote의 PC 프로그램은 인터넷 터널이 다시 시작될 때마다 주소가 바뀝니다. 이 Worker는 PC가
저장된 스마트폰마다 암호화해서 올린 현재 주소를 보관하고, 스마트폰이 읽어 가게 합니다. 내용은
스마트폰의 토큰에서 만든 키로 암호화되어 있어서 이 서버는 주소를 읽을 수 없습니다.

- `GET /v1/<slot>`: 보관된 글, 없으면 404
- `PUT /v1/<slot>` + `X-Write-Key` 헤더: 저장 (30일 뒤 자동 삭제)

## 직접 배포하기

1. Cloudflare 계정에 KV 네임스페이스를 하나 만듭니다.
2. `worker.js`를 Worker로 올리고, 그 KV를 `SLOTS`라는 이름으로 연결합니다.
3. PC에서는 환경 변수 `PHONEPC_RENDEZVOUS`에 Worker의 `https://` 주소를 넣고, 앱은 `web/app.js`의
   `RELAY_URL`을 같은 주소로 바꿔 다시 빌드합니다.
