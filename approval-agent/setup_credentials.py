"""포털 비밀번호를 Windows 자격 증명 관리자에 저장합니다 (파일에 남지 않음)."""
import getpass

import keyring
import yaml

from approve import BASE, KEYRING_SERVICE

cfg = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
user_id = cfg["portal"]["user_id"]
print(f"포털 아이디: {user_id}  (바꾸려면 config.yaml 의 portal.user_id 수정)")
pw = getpass.getpass("포털 비밀번호 (입력 내용은 보이지 않습니다): ")
keyring.set_password(KEYRING_SERVICE, user_id, pw)
print("저장 완료: Windows 자격 증명 관리자 > Windows 자격 증명 > " + KEYRING_SERVICE)
print("포털 비밀번호를 바꾸면 이 스크립트를 다시 실행하세요.")
