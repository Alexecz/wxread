# main.py 主逻辑：包括字段拼接、模拟请求
import os
import json
import time
import random
import logging
import hashlib
import requests
import urllib.parse
from push import push
from log_utils import setup_logging
from config import data, headers, cookies, READ_SECONDS_RANGE, READ_INTERVAL_RANGE, PUSH_METHOD, PUSH_ONLY_FAILURE, STATE_FILE, COOKIE_WARN_DAYS, book, chapter


# 加密盐及其它默认值
KEY = "3c5c8717f3daf09iop3423zafeqoi"
READ_URL = "https://weread.qq.com/web/book/read"
RENEW_URL = "https://weread.qq.com/web/login/renewal"
FIX_SYNCKEY_URL = "https://weread.qq.com/web/book/chapterInfos"
COOKIE_DATA_VARIANTS = [{"rq": "%2Fweb%2Fbook%2Fread", "ql": False},{"rq": "%2Fweb%2Fbook%2Fread", "ql": True},{"rq": "%2Fweb%2Fbook%2Fread"},]
REQUEST_TIMEOUT = (10, 30)
SYNCKEY_REPAIR_LIMIT = 3
SYNCKEY_REPAIR_DELAY = 5
AUTH_ERROR_CODES = {-2012, -2013}


def encode_data(data):
    """数据编码"""
    return '&'.join(f"{k}={urllib.parse.quote(str(data[k]), safe='')}" for k in sorted(data.keys()))


def cal_hash(input_string):
    """计算哈希值"""
    _7032f5 = 0x15051505
    _cc1055 = _7032f5
    length = len(input_string)
    _19094e = length - 1

    while _19094e > 0:
        _7032f5 = 0x7fffffff & (_7032f5 ^ ord(input_string[_19094e]) << (length - _19094e) % 30)
        _cc1055 = 0x7fffffff & (_cc1055 ^ ord(input_string[_19094e - 1]) << _19094e % 30)
        _19094e -= 2

    return hex(_7032f5 + _cc1055)[2:].lower()

def get_renewed_cookies():
    """调用续期接口，返回服务器下发的全部 cookie（wr_skey、wr_rt 等）"""
    for cookie_data in COOKIE_DATA_VARIANTS:
        try:
            response = requests.post(
                RENEW_URL,
                headers=headers,
                cookies=cookies,
                data=json.dumps(cookie_data, separators=(',', ':')),
                timeout=REQUEST_TIMEOUT,
            )
            if 'wr_skey' in response.cookies:
                return response.cookies.get_dict()
        except requests.RequestException as exc:
            logging.warning(f"refresh_cookie 请求失败，payload={cookie_data}，原因：{exc}")
    return None


def load_state():
    if not STATE_FILE or not os.path.isfile(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, encoding='utf-8') as f:
            loaded = json.load(f)
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state():
    if not STATE_FILE:
        return
    try:
        tmp = STATE_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_FILE)
    except OSError as exc:
        logging.warning(f"保存 cookie 状态失败：{exc}")

def fix_no_synckey():
    response = requests.post(
        FIX_SYNCKEY_URL,
        headers=headers,
        cookies=cookies,
        data=json.dumps({"bookIds":["3300060341"]}, separators=(',', ':')),
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()

refresh_print = setup_logging()

def refresh_cookie(strict=True):
    logging.info("刷新 cookie")
    renewed = get_renewed_cookies()
    if renewed:
        if renewed.get('wr_rt') and renewed['wr_rt'] != cookies.get('wr_rt'):
            logging.info("服务器换发了新的 wr_rt，已保存，凭证使用天数重新计算。")
            state['rt_since'] = int(time.time())
        cookies.update(renewed)
        state['cookies'] = {**state.get('cookies', {}), **renewed}
        save_state()
        logging.info(f"密钥刷新成功，新密钥：{cookies['wr_skey'][:2]}***")
        logging.info("重新本次阅读。")
        return True

    ERROR_CODE = "无法获取新密钥，当前登录状态可能已失效，终止运行。"
    if strict:
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise Exception(ERROR_CODE)

    logging.warning("启动时未获取到新密钥，保留现有 cookie 继续尝试阅读。")
    return False

# 若 curl 里的 wr_rt 没变（用户没更新 curl），则沿用上次续期保存的 cookie；否则重新开始计算凭证天数
source_rt = cookies.get('wr_rt')
state = load_state()
if state.get('source_rt') == source_rt and isinstance(state.get('cookies'), dict):
    cookies.update(state['cookies'])
    logging.info("已加载上次续期保存的 cookie。")
else:
    state = {'source_rt': source_rt, 'rt_since': int(time.time()), 'cookies': {}}
    save_state()

# renewal 失败不等于当前阅读会话已失效；启动时刷新失败也继续尝试阅读。
refresh_cookie(strict=False)
index = 1
lastTime = int(time.time()) - 30
synckey_repair_attempts = 0
target_seconds = random.randint(*READ_SECONDS_RANGE)
read_seconds = 0
logging.info(f"本次目标阅读时长：{target_seconds // 60} 分 {target_seconds % 60} 秒。")

while read_seconds < target_seconds:
    data.pop('s')
    data['b'] = random.choice(book)
    data['c'] = random.choice(chapter)
    thisTime = int(time.time())
    data['ct'] = thisTime
    data['rt'] = thisTime - lastTime
    data['ts'] = int(thisTime * 1000) + random.randint(0, 1000)
    data['rn'] = random.randint(0, 1000)
    data['sg'] = hashlib.sha256(f"{data['ts']}{data['rn']}{KEY}".encode()).hexdigest()
    data['s'] = cal_hash(encode_data(data))

    refresh_print(f"阅读进度: 第 {index} 次，已完成 {read_seconds}/{target_seconds} 秒")
    logging.debug("data: %s", data)
    try:
        response = requests.post(
            READ_URL,
            headers=headers,
            cookies=cookies,
            data=json.dumps(data, separators=(',', ':')),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        ERROR_CODE = f"阅读请求失败：{exc}"
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise RuntimeError(ERROR_CODE) from exc

    try:
        resData = response.json()
    except ValueError as exc:
        ERROR_CODE = f"read 接口返回非 JSON 响应，HTTP {response.status_code}。"
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise RuntimeError(ERROR_CODE) from exc

    logging.debug("response: %s", resData)

    if 'succ' in resData:
        if 'synckey' in resData:
            synckey_repair_attempts = 0
            lastTime = thisTime
            read_seconds += data['rt']
            index += 1
            refresh_print(f"阅读进度: 第 {index - 1} 次，已完成 {read_seconds}/{target_seconds} 秒")
            if read_seconds < target_seconds:
                time.sleep(max(1, min(random.randint(*READ_INTERVAL_RANGE), target_seconds - read_seconds)))
        else:
            synckey_repair_attempts += 1
            if synckey_repair_attempts > SYNCKEY_REPAIR_LIMIT:
                ERROR_CODE = f"连续 {SYNCKEY_REPAIR_LIMIT} 次未恢复 synckey，终止运行。"
                logging.error(ERROR_CODE)
                push(ERROR_CODE, PUSH_METHOD, is_success=False)
                raise RuntimeError(ERROR_CODE)

            logging.warning(
                "无 synckey，尝试修复（%d/%d）...",
                synckey_repair_attempts,
                SYNCKEY_REPAIR_LIMIT,
            )
            try:
                fix_no_synckey()
            except requests.RequestException as exc:
                ERROR_CODE = f"synckey 修复请求失败：{exc}"
                logging.error(ERROR_CODE)
                push(ERROR_CODE, PUSH_METHOD, is_success=False)
                raise RuntimeError(ERROR_CODE) from exc
            time.sleep(SYNCKEY_REPAIR_DELAY)
    else:
        err_code = resData.get('errCode')
        err_msg = resData.get('errMsg')
        logging.warning(
            "read 接口返回异常：HTTP %s，errCode=%s，errMsg=%s",
            response.status_code,
            err_code,
            err_msg,
        )

        if err_code in AUTH_ERROR_CODES:
            logging.warning("检测到登录/鉴权异常，尝试刷新 cookie...")
        else:
            logging.warning("未识别为已知鉴权错误，保留现有刷新流程尝试恢复...")
        refresh_cookie()

logging.info("阅读脚本已完成。")

rt_age_days = (time.time() - state.get('rt_since', time.time())) / 86400
logging.info(f"当前登录凭证已使用 {rt_age_days:.1f} 天。")
if COOKIE_WARN_DAYS and rt_age_days >= COOKIE_WARN_DAYS:
    push(
        f"微信读书登录凭证已使用 {rt_age_days:.1f} 天，实测约 7 天失效。\n请尽快在网页版重新抓取 read 接口的 curl 并更新到服务器。",
        PUSH_METHOD,
        is_success=False,
        summary="微信读书-Cookie 即将失效",
    )

if PUSH_ONLY_FAILURE:
    logging.info("PUSH_ONLY_FAILURE 已开启，成功不推送。")
elif PUSH_METHOD not in (None, ''):
    logging.info("开始推送...")
    push(f"微信读书自动阅读完成。\n阅读时长：{read_seconds // 60} 分 {read_seconds % 60} 秒。", PUSH_METHOD, is_success=True)
else:
    logging.info("未配置推送渠道，跳过推送。")
