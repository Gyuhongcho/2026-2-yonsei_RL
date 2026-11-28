# 로드맵 ② · 염리4 데이터 구축

**2026-11-29 독립 검토 통과 · 첫 알고리즘 비교용 공통 입력** [검토 기록](../../ORCHESTRATION.md#검토-기록)

대상과 기준 주간은 [연구범위](../../연구범위.md)를 따른다. 첫 알고리즘 비교 실험용 공통 입력은 아래에 기록했다. 앞선 출처별 자료와 결합 범위도 재현할 수 있다.

## 확보한 자료와 결과

| 자료 | 실제 확보 및 결합 | 사용 범위 |
| --- | --- | --- |
| 염리4 정비계획 | 서울시보 제4112호 고시 원문과 결정도를 확인했다. 정비구역 48,423㎡, 계획 1,120세대(분양 862·임대 258), 고시상 순증 354세대, 공공보행통로 1개소, 폭 10m를 기록했다. | 계획 세대수는 입주 후 수요 산식의 입력이다. 마포구 연속지적도에서 대표 지번 488-14의 PNU 1144010900104880014를 확인했다. 서울플랜+의 염리4 참고 구역(PRESENT_SN 11440UQ120PS202605210001)도 별도로 확보했다. 공간파일 면적 48,423.42㎡는 고시 면적과 0.42㎡ 차이다. [서울플랜+ SHP](https://data.seoul.go.kr/dataList/OA-22712/F/1/datasetView.do) 공공보행통로의 구체 연결 좌표와 최종 출입 지점은 확정하지 않았다. 북측 대흥로30길 주정차 금지 표지판은 고시의 장래 계획으로 기록하며, 현행 시행 여부와 버스 정차 예외는 별도로 확인한다. [서울시보 제4112호, 384~412쪽](https://event.seoul.go.kr/seoulsibo/detailview.do?cn_seq=MjYyODk%3D) |
| 버스망과 구간 소요시간 | 2026-11-02 노선·정류소 스냅샷과 2026-11-09~13의 07·08시 구간 자료를 결합했다. 노선 ID, 출발·도착 순번, 출발·도착 정류소 ID를 모두 맞췄다. **구역 내부의 연속 정류장 구간 700개 중 612개**에 양의 관측값이 하나 이상 있다. | 0과 무기입 값을 이동시간 0으로 채우지 않았다. 원본 수치·일시·중앙값을 보존했고, 원본 시간 단위의 명시적 확인은 남아 있다. 현행망 평가용으로 경계 안 정류소 218개와 경계 안 정류소를 경유하는 89개 노선의 전체 경유 순서를 보존했으나 그중 정류소 위치 원본과 직접 연결되지 않은 키도 있다. 내려받은 기본정보 XLSX에는 노선명·ID 두 열만 있었다. [정류소](https://data.seoul.go.kr/dataList/OA-15067/A/1/datasetView.do) · [경유 순서](https://data.seoul.go.kr/dataList/OA-1095/F/1/datasetView.do) · [운행시간](https://data.seoul.go.kr/dataList/OA-21217/S/1/datasetView.do) · [배차 API 명세](https://t-data.seoul.go.kr/dataprovide/trafficdataviewopenapi.do?data_id=1053) |
| 철도 거점과 출입구 후보 | 서울 T Data 역사 중심 좌표로 다섯 거점을 모두 확인했다. OSM의 지하철 출입구 위치는 후보 지도에 별도로 보존했다. | 역사 중심은 거점 식별에 쓴다. 출입구 ID 대조와 거점별 보행망 연결, 철도 구간 시간·대기는 추가 확보가 필요하다. [T Data 역사 좌표](https://t-data.seoul.go.kr/dataprovide/trafficdataviewfile.do?data_id=36) · [서울시 보행망](https://data.seoul.go.kr/bsp/wgs/dataView/data300View/5803.do) |
| 사전 OD | 기준 주간 5일의 시간별 대중교통 OD에서 출발과 도착 ID가 모두 탐색 경계 안의 버스 정류소 ID인 행을 추출했다. 8,416개 시간대·기종점 조합에서 승객 수 38,535건이었다. 별도로 2026-10-29 공개 생활이동에서 염리동 행정동(11440610) 07·08시 출발의 목적지·수단별 676개 조합, 추정 이동량 6,350.99를 집계했다. | 버스 OD는 실제 대중교통 이용의 일부다. 생활이동은 다른 날짜의 행정동 단위 참고치다. 두 자료를 합산하거나 염리4 입주 후 격자 OD로 대체하지 않는다. [정류장·역사 OD](https://data.seoul.go.kr/dataList/OA-21222/F/1/datasetView.do) · [생활이동](https://data.seoul.go.kr/dataList/OA-22657/F/1/datasetView.do) · [행정동 코드](https://golmok.seoul.go.kr/images/adstrd_code.pdf) |
| 도로·보행 후보 | 탐색 범위를 OSM 9개 타일에서 내려받아 도로·보행 선형, 회전 관계, 출입구 후보를 별도 레이어로 만들었다. | OSM 회전 태그는 후보 교차로를 찾는 데 쓴다. 규제 태그가 없는 연결을 허용 회전으로 채우지 않았다. 본 모형에는 차로·차종별 회전, 도로 폭·차량 통과, 정차 및 기종점 회차를 확인한 값만 넣는다. [OSM 저작권·ODbL](https://www.openstreetmap.org/copyright) · [표준 노드·링크 구축기준](https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulId=32722&efYd=0) |

[supplementary_timing.json](supplementary_timing.json)에는 같은 기준 주간의 버스 정류소별 운행횟수, 2025-09-30 철도 시각표의 지역 역사 1,142행(요일 코드 DAY 420행, SAT 255행, END 255행, 빈값 212행), 2024-08-10 표준 역간 소요시간을 저장했다. 버스 운행횟수는 시간대별 서비스 수준을 확인하는 근거다. 개별 도착 시각이 없으므로 실제 평균 대기시간은 계산할 수 없다. 철도 자료는 시나리오에 쓸 수 있으며, 2026년 기준 주간과 시점이 다르다. [버스 운행횟수](https://data.seoul.go.kr/dataList/OA-21220/F/1/datasetView.do) · [철도 시각표](https://data.seoul.go.kr/dataList/OA-22522/F/1/datasetView.do) · [철도 표준 시간](https://data.seoul.go.kr/dataList/OA-12034/F/1/datasetView.do)

## ②단계 완료 기준

1. **도로와 정류장.** 기존 버스가 실제로 지나는 것으로 확인된 방향성 도로 구간·회전과 정류장·기종점으로 첫 탐색 환경을 만든다. 정류장 방문 순서는 실제 노선 경로 또는 별도 주행 근거와 대조한다. 경로가 확인되지 않은 연결은 탐색에서 제외하고, 포함한 구간과 근거 및 제외 범위를 기록한다.
2. **수요.** 염리동 평일 아침의 목표 범위 내 목적지 분포와 계획 1,120세대를 이용해 입주 후 외향 OD 시나리오를 만든다. 입주율, 가구당 통행 발생률, 목적지·격자 배분과 적용 근거를 기록하고 기존 사업지 통행의 중복 가산을 피한다. 정류장 OD는 현행 대중교통 이용 패턴을 대조하는 데 사용한다. 입주 후 격자 OD는 시나리오 추정치로 표시한다.
3. **접근시간.** 단위가 확인된 버스 구간 관측시간과 근거를 기록한 모델 시간, 보행속도, 배차·대기 가정을 결합한다. 장래 출입구의 위치가 확정되기 전에는 도면에 근거한 대표 접근점과 연결 경로를 사용한다. 확인되지 않은 이동시간은 결측으로 두고, 보완 방법 또는 공통 평가 범위를 명시한다. 현행망과 노선 추가망을 같은 조건으로 계산할 수 있어야 한다.
4. **공통 실험 입력.** 방향성 탐색 환경, OD·접근시간 시나리오, 운행 및 평가 제약값을 하나의 버전으로 고정한다. 해당 입력으로 두 보상 항목을 계산할 수 있으면 오케스트레이터에게 ② 완료 검토를 요청한다. ③에서는 A와 B에 같은 입력을 사용하고, 접근점·배차·수요 가정을 바꿨을 때 알고리즘 비교 결과가 달라지는지 확인한다.

[settings.json](settings.json)의 `first_comparison_input`에서 공통 실험 버전을 확인할 수 있다. 실험에서 채택한 모형값은 [experiment_parameters.json](experiment_parameters.json)에 있다. 최종 권고 단계에서는 상위 노선의 실제 차로별 회전·신규 정차·회차 가능 여부와 장래 출입구 연결을 대조한다. [지정 고시](https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=631938) · [마포구 연속지적도](https://www.data.go.kr/data/15162460/fileData.do)

### 완료 기준의 선행연구 근거

- **도로망과 기종점.** Heyken Soares 등(2019)은 노팅엄의 실제 도로망에서 통행시간을 계산하고, 기존 버스의 운행 패턴에서 기종점 후보를 찾았다. 실제 노선과 최적화 노선을 비교할 때는 모든 노선에 같은 배차 간격을 가정했다. 염리4의 첫 실험에서는 기존 운행을 도로·기종점 확인의 출발점으로 삼고, 두 알고리즘에 공통 배차 가정을 적용한다. [Heyken Soares 등, §2.4–2.6·§5](https://orca.cardiff.ac.uk/id/eprint/124587/1/HeykenSoares2019_Article_AnAdaptiveScaledNetworkForPubl.pdf)
- **수요와 이동시간의 구성.** 노팅엄 연구는 인구총조사의 통근 자료에서 OD 행렬을 구성했다. Yoo 등(2023)은 정류장, 도로 연결별 이동시간, OD 행렬이 주어진 버스 벤치마크에서 RL을 검증하고 환승시간을 가정했다. Wei 등(2020)은 이동 기록을 격자에 배분해 OD를 계산했다. 염리4의 입주율·가구당 통행 발생률·도면상 대표 접근점은 지역 자료에 근거해 정할 별도 가정으로 기록한다. [Heyken Soares 등, §2.6](https://orca.cardiff.ac.uk/id/eprint/124587/1/HeykenSoares2019_Article_AnAdaptiveScaledNetworkForPubl.pdf) · [Yoo 등, §6.1](https://link.springer.com/article/10.1007/s12469-022-00319-y) · [Wei 등, §5.1](https://doi.org/10.1145/3394486.3403315)

## 첫 알고리즘 비교용 공통 입력

| 입력 | 구축 방법과 적용 범위 |
| --- | --- |
| [방향성 도로·정류장·기종점](experiment/network.json) | 기준 주간 아침 운행이 관측된 79개 노선의 TOPIS 선형과 정류장 순번을 2026-11-29에 수집했다. 정류장 ID·순서가 11월 2일 자료에도 일치하고, 정류장이 선형에서 45m 안에 있고, 연속 선형 점 사이 최대 간격이 200m 이하이며, 방향 링크가 모두 있고, 분석 경계 안에 있는 구간을 채택했다. 근거 구간 695개 중 정류장 쌍과 방향 링크열이 같은 구간을 합쳐 행동 372개와 정류장 178개를 구성했다. 전이는 같은 정류소 ID와 방향 링크에서만 허용하며 선형 끝점 차이가 20m 이하여야 한다. 기점은 사업지 기준점 1.5km 안의 공개 기점·회차 지점이며 종점은 도착 방향에서 TOPIS 회차 표시가 있는 곳이다. 기존 운행으로 확인되는 범위에서 탐색한다. [서울 TOPIS 노선 지도](https://topis.seoul.go.kr/map/openBusMap.do) |
| [입주 후 수요](experiment/demand.json) | 2026-10-29 염리동 아침 07·08시 생활이동 추정량 6,350.99를 2026년 10월 주민등록 7,680세대로 나누어 아침 두 시간 동안 가구당 약 0.827통행으로 놓았다. 전체 수단과 목적을 포함한 행정동 이동량을 이용한 대리값이다. 1,120세대에 입주율 75·90·100% 및 가구당 통행 발생률 배수 0.8·1.0·1.2를 각각 적용했다. 모형 범위 내 추정량은 약 160·240·320통행이다. [서울시 생활이동](https://data.seoul.go.kr/dataList/OA-22657/F/1/datasetView.do) · [행정안전부 주민등록 인구통계](https://jumin.mois.go.kr/statMonth.do) · [서울시보 4112호](https://event.seoul.go.kr/seoulsibo/detailview.do?cn_seq=MjYyODk%3D) |
| [보행·이동·대기시간](experiment/passenger_times.json) | OSM 보행망에서 시속 4.32km를 적용했다. 서울시보 409쪽 결정도의 공공보행통로 북측과 남동측 끝을 사업지 경계의 대표 접근점으로 두었다. 다섯 거점의 OSM 출입구 28개를 서울시 역사 중심 좌표와 거리 기준으로 연결했다. 기존 버스는 구간 관측시간과 시간당 운행횟수에서 얻은 배차 절반을 적용했다. 구간 관측시간은 원자료 단위 표기가 없어 TOPIS 경로와 겹치는 구간·시간대 9,503건으로 추정했다. 수치를 초로 읽으면 중앙 주행속도는 14.335km/h, 분으로 읽으면 0.239km/h다. 결측 구간은 TOPIS 거리와 중앙 속도로 보완하고, 거리 선형도 없으면 정류장 직선거리의 1.35배를 썼다. 둘 다 불가한 구간은 해당 시간대 승차 그래프에서 제외했다. 철도는 두 끝 역을 모두 보행망에 연결할 수 있는 2·5·6호선의 지역 인접 구간과 과거 평일 시각표의 배차 대리값을 썼다. [서울시보 4112호](https://event.seoul.go.kr/seoulsibo/detailview.do?cn_seq=MjYyODk%3D) · [OSM 저작권 및 데이터](https://www.openstreetmap.org/copyright) |
| [실험 설정](experiment_parameters.json) | 신규 노선 배차 8분, 정류장당 정차 0.3분, 거리 5km·운행시간 35분·정류장 16개 상한, 정류장 사이 80–850m, 대표 접근점 보행 5분을 가정했다. 250m 주거 격자 106개를 기준망 접근시간으로 정렬하고 가장 오래 걸리는 27개를 고정했다. OD 점수는 기준망보다 2분 이상 줄어드는 추정 통행의 비율이다. 접근성 점수는 저접근 격자 평균 거점 접근시간의 감소율이며 시간 상한은 60분이다. 두 항목은 각각 50% 반영한다. |

각 시간대·목적 행정동의 생활이동량에 계획세대수, 입주율, 통행 발생률 배수를 곱하고 7,680세대로 나눈다. 이를 사업지와 출발 격자가 겹치는 면적 비중 및 도착 행정동 중 탐색 경계 안의 면적 비중으로 나눈다. 도착 면적에서 사업지를 제외하며, 범위 밖 통행은 범위 안으로 재배분하지 않는다. 상주 세대의 실제 통행 여부와 행정동 내부 목적지 분포에는 이 대리값이 적용된다. 저·기준·고 시나리오는 규모 차이를 보여 준다. 목적지 비중을 공통으로 적용했으므로 정규화한 OD 점수의 수요 민감도를 보려면 ③에서 목적지 비중도 바꿔야 한다. 정류장 관측 OD는 [검증 결과](experiment/verification.json)에 별도로 집계했다. [행정동 경계, 통계청 SGIS 기반 2026-10-01 버전](https://github.com/vuski/admdongkor/tree/078ef4ac13b8bfeb215d2eabace49f4fdea71d5e/ver20261001)

### 공통 입력 작동 확인

두 시간대의 현행망에서 출발 격자 3개와 목적 행정동 16개의 OD 시간 96개를 계산했다. 5만 개의 부분 경로 후보를 확인하면서 제약을 만족한 서로 다른 정류장 순서 25개를 골라, 노선을 추가한 뒤 두 점수를 계산했다. 이 25개는 같은 기점에서 출발하는 진단 표본이다. 기본 배차 8분에서 두 점수는 25개 모두 0이었다. 경로별 결과는 [verification.json](experiment/verification.json)에 있다. 가능한 전체 노선의 성능이나 A와 B의 우열은 ③의 비교 실험에서 따로 평가한다.

## 파일과 재현

수도권 생활이동 집계의 출처: 서울특별시·KT, 서울시 통신데이터. 도로 후보 자료의 출처는 © OpenStreetMap contributors이며 ODbL 1.0에 따라 제공한다. [생활이동 이용조건](https://data.seoul.go.kr/dataList/OA-22657/F/1/datasetView.do) · [OpenStreetMap 저작권](https://www.openstreetmap.org/copyright)

- [coverage.json](coverage.json)은 실제 결합 범위와 원자료 SHA-256을 포함한다.
- [bus.json](bus.json), [rail.json](rail.json), [demand.json](demand.json), [osm_candidate_network.json](osm_candidate_network.json)은 출처별 중간 입력이다. [redevelopment_reference.geojson](redevelopment_reference.geojson)은 서울플랜+ 면을 WGS84로 변환한 연구용 경계다. `local_stop_ids`는 정류소 원본 좌표가 탐색 경계 안에 있는 키다. 운행시간 배열은 `[관측일, 출발시, 원본수치]`다. `local_bus_to_bus_od`에는 양 끝이 이 로컬 집합에 속한 공개 OD만 들어 있다.
- [source_manifest.json](source_manifest.json)에 내려받은 자료와 링크·파일 식별자를 적었다. `raw/`는 재현용 로컬 원본이다. [build.py](build.py)는 Python 3.11 이상과 `openpyxl`·`pyshp`·`pyproj`로 실행한다.

```powershell
python data/yeomni4_stage2/build.py --raw data/yeomni4_stage2/raw
python data/yeomni4_stage2/build_experiment.py --raw data/yeomni4_stage2/raw
```

공통 입력 빌더는 Python 3.11 이상과 `networkx`·`numpy`·`scipy`·`pyproj`·`shapely>=2.1`을 사용한다. [원자료 목록](source_manifest.json)의 26개 파일은 `raw/`에, 추가 원본 세 개는 `raw/experiment/`에 둔다. TOPIS에서 `topis_route_evidence.json`을 만들 때는 노선별 `routId`를 `selectBusLineList.do`와 `selectBusLineStnList.do`에 제출해 지도에 표시되는 전체 선형과 경유 정류장을 함께 저장했다. 주민등록 원본 `resident_households_202610.csv`는 주민등록 인구통계의 2026년 10월 행정동별 인구 및 세대 CSV이며, `administrative_boundaries_20261001.geojson`은 위에 연결한 커밋의 `HangJeongDong_ver20261001.geojson`이다. 추가 원본의 해시는 [verification.json](experiment/verification.json)에 있다.
