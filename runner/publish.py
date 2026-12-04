"""화요일 발행: 사내 단계가 만든 newsletter.eml(받는 사람이 비어 있는 초안)을 runner.local.yaml의 publish.to_addrs로 보낸다.
SMTP 접속은 mail.local.yaml(사외 패키지 발송과 같은 설정·비밀번호 환경변수)을 쓴다. 비밀번호는 파일에 쓰지 않는다."""
import email
import email.policy
import smtplib
from email.utils import make_msgid
from pathlib import Path

from collector.mailer import MailError, _connect, get_password, load_config


def send_newsletter(root, eml_path, conf, dry_run=False, out=print, environ=None):
    cfg = load_config(conf.get("mail_config") or Path(root) / "mail.local.yaml")
    to = [a for a in conf.get("to_addrs") or [] if isinstance(a, str) and "@" in a]
    if not to:
        raise MailError("publish.to_addrs가 비어 있습니다")
    msg = email.message_from_bytes(Path(eml_path).read_bytes(), policy=email.policy.default)
    for h in ("To", "From", "Message-ID"):
        del msg[h]
    msg["From"] = conf.get("from_addr") or cfg["from_addr"]
    msg["To"] = ", ".join(to)
    msg["Message-ID"] = make_msgid()
    if dry_run:
        out(f"[dry-run] 발행 제목: {msg['Subject']} · 받는 사람 {len(to)}명 · 보내지 않았습니다")
        return None
    password = get_password(cfg, environ)
    try:
        with _connect(cfg) as smtp:
            smtp.login(cfg["username"], password)
            smtp.send_message(msg, to_addrs=to)
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"발행 메일 발송 실패: {type(e).__name__}")
    out(f"발행 완료: {msg['Subject']} (받는 사람 {len(to)}명)")
    from .core import now
    return {"sent_at": now(), "recipients": len(to), "message_id": msg["Message-ID"]}
