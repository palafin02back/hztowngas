"""Constants for the TownGas Meter integration."""

DOMAIN = "hztowngas"

CONF_AUTH_CODE = "auth_code"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_SUBS_ID = "subs_id"
CONF_SUBS_CODE = "subs_code"
CONF_ORG_ID = "org_id"
CONF_CLIENT_ID = "client_id"
CONF_ORG_CODE = "org_code"
CONF_ORG_NAME = "org_name"
CONF_API_HOST = "api_host"
CONF_OAUTH_HOST = "oauth_host"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TOKEN_REFRESH_INTERVAL = "token_refresh_interval"
CONF_TOKEN_EXPIRES_IN = "token_expires_in"
CONF_TOKEN_CREATE_TIME = "token_create_time"

DEFAULT_SCAN_INTERVAL = 21600          # seconds — data fetch every 6 hours
DEFAULT_TOKEN_REFRESH_INTERVAL = 1800  # seconds — token refresh every 30 min (keepalive)
DEFAULT_HOST = "weixin.towngasvcc.com"
DEFAULT_CLIENT_ID = "pe92a8wechatYH0105"
DEFAULT_ORG_CODE = "YH0105"
DEFAULT_ORG_NAME = "杭州港华燃气有限公司"

DEFAULT_APPID = "wxc4be7dee36d3b4a2"
SIGN_SALT = "hbasesoft.com-prod"
OAUTH_PATH = "/vcc-oauth"
API_PATH = "/nv1/vcc-cbs"
DEFAULT_API_BASE = f"https://{DEFAULT_HOST}{API_PATH}"
DEFAULT_OAUTH_BASE = f"https://{DEFAULT_HOST}{OAUTH_PATH}"
AUTH_ERROR_CODES = frozenset({"20001", "40058"})

BILL_CACHE_LIMIT = 36
BILL_STORAGE_VERSION = 1
HISTORY_PAGE_SIZE = 30
DISCOVERY_CLIENT_ID = "pe92a8wechatWJ0105"
OFFICIAL_SITE_LIST_URL = (
    "https://www.towngas.com.cn/dev-api/site/type/site/list"
    "?pageNum=1&pageSize=10000&typeId=483"
)
CUSTOM_REGION_VALUE = "__custom__"

NB_DAILY_LOOKBACK_DAYS = 90
NB_DAILY_CACHE_LIMIT = 365
NB_DAILY_ATTRIBUTE_LIMIT = 90
NB_DAILY_STORAGE_VERSION = 1
SNAPSHOT_STORAGE_VERSION = 1
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 NetType/WIFI "
    "MicroMessenger/7.0.20.1781(0x6700143B) WindowsWechat(0x63090c33) XWEB/14315 Flue"
)
