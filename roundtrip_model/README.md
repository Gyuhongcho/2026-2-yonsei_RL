# 염리4 왕복 노선 탐색

2026년 11월 30일 팀 커밋 `9165177`의 왕복 설계를 실행하는 모형이다. 빔 탐색과 표 기반 Monte Carlo Control이 공통 도로망, 정차 지점, 전이, 완성 노선 평가기를 사용한다. 설치와 실행은 저장소 루트에서 한다.

```sh
python3 -m pip install -r roundtrip_model/requirements.txt
python3 -m roundtrip_model.export_network --check
python3 -m roundtrip_model --output /tmp/yeomni4-comparison.json
python3 -m roundtrip_model.diagnostics /tmp/yeomni4-comparison.json --output /tmp/yeomni4-diagnostics.json
```

[공통 탐색망](../data/yeomni4_stage2/roundtrip/common_search_network.json)은 방향성 OSM 링크 9,688개, 방향별 정차 후보 199개, 기종점 조합 10,736개, 필수 접근점과 회전 제한을 기록한 스냅샷이다. 링크·정차·기종점 순서는 두 알고리즘의 공통 입력 순서를 따른다. 현행망 기준 평가를 위한 기존 버스 도로·정차 연결은 종전 `roundtrip/network.json`에 있다. 기존 정차 후보의 방향 근거를 추정할 때는 관측 선형의 정류장 부근 진행 방향을 사용한다. `export_network --check`는 입력 파일의 줄바꿈을 LF로 통일해 계산한 해시와 재구성한 탐색망을 저장된 스냅샷과 대조한다.

이대부고는 서울시 정류장 좌표를 이용해 ARS 13120과 13121을 각각 OSM의 진행 방향 링크에 수동 매칭했다. [보완 입력](../data/yeomni4_stage2/roundtrip/idae_bugo_osm.json)의 40개 링크는 금화터널 전 봉원고가 아래 회차와 탐색 경계 안 복귀에 해당한다. 도로망에서 확인한 13120 도착 → 13121 출발 연결은 약 217m다. 기존 결과의 실험 입력은 PR #2 시점의 공통망이며, 이 보완 입력을 대상으로 비교 실험을 다시 실행하지 않았다.

`diagnostics`는 본 실행에서 선택한 ε와 시드, 완성 노선 평가 예산으로 Q값 갱신을 끈 탐색을 재실행한다. RL이 선택한 기종점 조합의 초기 빔 순위도 같은 동점 처리 규칙으로 계산한다. 본 실행과 같은 에피소드 상한을 사용하며, 기본값은 3,000이다. [실험 인사이트](../RL_실험_인사이트.md)

`--smoke-days 1 --budget 2 --beam-widths 8 --epsilons .25 --seeds 42`를 추가하면 파이프라인을 짧게 확인할 수 있다. 본 실행에서 두 방법은 학습 날짜로 탐색하며, 조정 날짜에서 시드별 후보의 평균 점수로 설정을 고른다. 후보를 못 찾은 시드는 설정을 비교할 때 −1점으로 센다. 설정을 고른 뒤 최종 평가 날짜에서 고정된 노선을 다시 평가한다. 10월 27일 오전을 포함한 민감도 결과는 별도 필드에 기록한다. JSON에는 구성 점수, 공통 완성 노선 평가 횟수, 최고 점수 추이, 후보를 낸 실행 비율, 소요 시간, 정차 좌표, 방향별 OSM 링크와 회차 링크가 들어간다.

## 공통 탐색 설정

기본 실행에서는 두 방법이 각각 공통 후보군에서 기종점을 탐색한다. 운영 중인 기종점 고정 실험은 운영 근거와 회차를 확인해 사전 선정한 조합별로 실행한다. `--terminal-pair SITE_DEPARTURE SITE_ARRIVAL OUTER_ARRIVAL OUTER_DEPARTURE`에 공통 탐색망의 방향별 정차 ID 4개를 순서대로 주면 빔과 RL이 같은 조합을 사용한다. 실행기는 공통망의 시작 조합에 해당하는지 확인한다. 운영 근거와 공통망 버전은 실행 전에 따로 기록한다. 선택한 조합은 결과 JSON의 `config.fixed_terminal_pair`에 저장되어 진단 실행에도 적용된다. [연구계획 §6](../연구계획.md#6-비교-실험과-노선-선정)

- `config.json`에 도로 등급·접근·서비스도로 규칙을 고정했다. 도로에서 바로 반전하는 U턴은 금지하고, OSM 회전 규칙이 허용하는 도로 블록을 이용한다. 회차는 최대 850m·5분, 두 방향과 두 회차의 전체 시간은 최대 80분으로 가정했다. 방향별 5km·35분·16개 정류장 상한과 80–850m 정류장 간격을 적용했다. 종점 대기시간은 0분이다.
- 기존 정류장은 관측 선형에서 정차 지점의 진행 방향을 추정해 OSM 링크에 붙였다. 기존 버스의 정류장 방문 순서와 정류장 간 연결은 현행망 평가에 사용한다. 신규 제안 지점 20곳은 공통 후보에 넣었다. 신규 노선 주행 시간은 15km/h, 배차 8분과 정차 0.3분을 가정했다.
- 기종점은 120m 이내의 반대 방향 정차 지점 조합 중 회차가 가능한 곳에서 만든다. 염리4 쪽은 적어도 한 지점이 필수 접근점을 서비스하는 조합이다. 출발·복귀의 각 방향에서 모든 필수 접근점을 서비스해야 한다. 도로 탐색은 동일 정차점·도착 회전 상태별 최단 경로를 유지하므로, 같은 회전 상태에서 더 긴 우회 경로가 있어도 생략될 수 있다.
- 빔 부분 순위의 연속형 편익은 첫 학습일에서 계산한다. 출입구 서비스, 남은 운행시간과 목표까지의 진행 정도도 사용한다. Monte Carlo Control은 성공 시 공통 점수, 실패 시 −1점, 중간 보상 0을 사용하고 할인율은 1이다. 동일 Q값의 행동 중에서는 공통 도로망에서 남은 정차 수 하한이 낮은 쪽을 우선한다. 두 방법 모두 완성 점수를 요청할 때마다 예산을 사용한다.
- 날짜별 현행 버스 운행시간과 운행횟수로 기준망을 재계산한다. 정류장별 횟수가 빠진 경우 같은 노선·시각의 중앙값을 쓰고, 구간시간이 빠진 경우 정류소 좌표에서 계산한 거리의 1.35배와 설정 속도로 추정한다. 철도·보행은 커밋에 포함된 참고 자료를 사용한다. 통행량은 입주 후 추정값이다. 제안 정차와 회차의 실차 가능성은 최종 권고 단계의 현장 확인 대상이다.


## 공통 기종점 실험

이대역 쪽과 이대부고의 방향별 정차 지점 네 곳, 운영 근거와 사전 선정 규칙은 [기종점 프로필](../data/yeomni4_stage2/roundtrip/fixed_terminal_pair_idae.json)에 기록했다. `--terminal-profile`은 이 조합을 두 방법에 동일하게 고정하고 프로필을 결과 JSON에 담는다. 아래 세 실행은 보완된 같은 탐색망, 시드 42·43·44, 이전 실험에서 선택한 빔 폭 8과 ε=0.35를 쓴다.

```sh
profile=data/yeomni4_stage2/roundtrip/fixed_terminal_pair_idae.json

python3 -m roundtrip_model --terminal-profile "$profile" \
  --beam-widths 8 --epsilons .35 --seeds 42 43 44 --budget 12 --output /tmp/yeomni4-fixed-idae.json
python3 -m roundtrip_model --terminal-profile "$profile" \
  --beam-widths 8 --epsilons .35 --seeds 42 43 44 --budget 8 --output /tmp/yeomni4-fixed-idae-matched-8.json
python3 -m roundtrip_model \
  --beam-widths 8 --epsilons .35 --seeds 42 43 44 --budget 12 --output /tmp/yeomni4-free-same-network.json
```

`completed_evaluations`는 완성 노선 평가 요청 수이며, `unique_completed_routes`는 그 안에서 정차 순서와 양방향 도로·회차 링크열이 서로 다른 왕복안 수다. 같은 안을 다시 평가하면 요청 예산을 한 건 쓴다. [결과 및 해석](../공통_기종점_실험_결과.md)
