# BookOasis Plugins

BookOasis 사용자를 위한 메타데이터 플러그인 모음입니다.

## 플러그인

### 시리즈 추적 센터 (`series_tracker`) v1.6.0

연재/휴재/완결 상태와 최근 업데이트를 시리즈 단위로 모아 보여줍니다.
카카오페이지·리디·네이버웹툰·네이버시리즈·원스토리·레진코믹스·봄툰·
미스터블루·마나부·북큐브·탑툰·투믹스·교보문고의 공개 검색/상세 정보와
대조해 메타데이터 상태 불일치를 찾고, 신뢰도 95% 이상인 경우에만
미리보기 확인 후 메타 상태를 수정할 수 있습니다. 작품 URL을 붙여넣어
외부 ID로 직접 검증할 수도 있습니다.

자세한 내용은 [`series_tracker/README.md`](series_tracker/README.md)를 보세요.

### 라이브러리 닥터 (`library_doctor`) v1.1.1

라이브러리별 메타데이터 품질 점수, 필드별 누락률, 중복 후보와
보강 큐를 한 화면에서 읽기 전용으로 진단합니다.
자동 삭제·자동 병합·메타데이터 수정은 하지 않습니다.

자세한 내용은 [`library_doctor/README.md`](library_doctor/README.md)를 보세요.

## 설치

1. 원하는 플러그인 폴더(`series_tracker` 또는 `library_doctor`)를
   BookOasis의 `plugins/metadata/` 아래에 복사합니다.
2. BookOasis를 재시작합니다.
3. 사이드바에 "시리즈 추적 센터" / "라이브러리 닥터" 카테고리가 생깁니다.

두 플러그인 모두 관리자 전용(`admin_only`)입니다.

## 라이선스

AGPLv3 (BookOasis 코어와 동일). `LICENSE` 파일을 보세요.
