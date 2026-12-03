# 개발서버 자동 배포

`main`에 push하면 GitHub Actions가 Java 제품판(`product/was`)과 공용 화면(`src/web`)을 빌드합니다. Java 테스트, 제품판 내보내기 테스트, 배포 복구 테스트를 통과한 커밋만 `dev-<전체 커밋 SHA>` prerelease에 패키지를 게시합니다. 개발서버는 1분마다 최신 `main`을 확인하고, 그 커밋의 성공한 패키지가 있을 때 배포합니다. 로컬 commit만 한 경우에는 원격에 push해야 합니다.

현재 대상은 `192.168.1.57`의 `/home/fradmin/formreader-product`, Compose 프로젝트 `formreader-product`입니다. 기존 `compose.yaml`, `compose.ftp.yaml`, `.env`, DB와 문서 볼륨을 사용합니다. 배포는 WAR, 공용 화면, 동일 버전 JDBC 드라이버를 교체하고 Nginx·Tomcat만 다시 생성하므로 잠시 요청이 끊길 수 있습니다. MariaDB 컨테이너와 계정·문서 데이터는 유지합니다. DB 스키마, 런타임 이미지, Nginx/Tomcat 설정 변경은 이 배포기가 적용하지 않습니다.

## 최초 설치

PC의 PowerShell에서 실행합니다. SSH·sudo 비밀번호는 터미널에서 입력합니다.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\jjdong\Desktop\08. TextSense\formreader\product\scripts\cicd\install.ps1"
```

현재 저장소는 공개 저장소이므로 서버에 GitHub 계정·PAT·SSH 배포 키를 저장하지 않습니다. GitHub 관리자 권한, self-hosted runner, 외부에서 들어오는 웹훅 포트도 필요하지 않습니다. 저장소를 비공개로 바꾸면 다운로드 인증을 별도로 구성해야 합니다.

설치·업데이트 시 현재 VPN 주소를 확인하고 첫 배포를 동기 실행한 뒤 배포 상태를 출력합니다. 아직 GitHub CI가 끝나지 않았다면 기존 앱을 유지하고 타이머가 패키지 게시를 기다립니다.

설치기는 현재 컨테이너의 실제 bind mount와 문서 볼륨을 먼저 검사합니다. 기존 `.env`와 VPN 프로필 파일은 수정하지 않습니다. 새 버전의 `/api/ready`에서 기존 MariaDB 준비 상태를 확인하고, Tomcat이 실제로 새 WAR를 받았는지 검사합니다. 실패하면 이전 앱 파일로 복구하고 해당 커밋의 반복 배포를 중단합니다. 최근 앱 백업 5개는 런타임의 `.deploy/backups`에 보관합니다.

배포 전과 파일 교체 직후에 `formreader-ocr` VPN 인터페이스와 OCR망 경로를 검사합니다. VPN이 없으면 현재 앱을 중단하지 않습니다. FTP 바인딩·결과 수신 주소는 현재 호스트 VPN 주소를 사용하고, 기존 입력 URL이 같은 VPN 대역의 고정 IP를 사용한다면 함께 갱신합니다. `.env` 파일은 수정하지 않고 Compose 실행 환경에만 적용합니다. VPN 주소 변경은 새로운 Git 커밋이 없어도 주기 검사에서 감지해 앱 컨테이너에 반영합니다.

## 상태 확인

```bash
sudo systemctl status formreader-update.timer --no-pager
sudo journalctl -u formreader-update.service -n 60 --no-pager
sudo python3 /usr/local/lib/formreader-cicd/deploy.py status
```

`Waiting for a successful CI package`는 아직 해당 커밋의 빌드·패키지 게시가 완료되지 않았다는 뜻이며 기존 앱이 유지됩니다. GitHub Actions와 Releases에서 해당 SHA를 확인합니다. `deployed_revision`이 실제 배포한 전체 Git SHA입니다.

일시 장애의 원인을 해결한 뒤 실패 커밋을 다시 시도하려면:

```bash
sudo python3 /usr/local/lib/formreader-cicd/deploy.py update --retry
```

자동 배포 확인을 중단하려면:

```bash
sudo systemctl disable --now formreader-update.timer
```

실행 중인 배포도 중단해야 한다면 `sudo systemctl stop formreader-update.service`를 실행합니다. 파일 교체가 시작된 배포를 종료하면 이전 앱으로 복구를 시도합니다. 배포기 코드·설정 변경은 설치기를 다시 실행해 서버에도 반영합니다.

## 검증 범위

워크플로는 현재 서버와 같은 Java 제품판을 대상으로 합니다. Node.js Pilot 서버는 별도 런타임이며 이 배포로 전환하거나 배포하지 않습니다. 문서 OCR 전체 흐름은 VPN과 고객 OCR 엔진이 필요하므로 배포 후 실제 문서로 확인합니다. 자동 복구는 앱 파일에 적용되며 데이터베이스 변경을 되돌리는 기능은 아닙니다.
