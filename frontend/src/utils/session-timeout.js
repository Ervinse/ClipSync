/**
 * 会话超时：登录用户的空闲检测与自动续期
 *
 * - 活动：鼠标、键盘、滚轮、触摸，以及页面里任意元素的滚动（scroll 不冒泡，在捕获阶段监听）。
 *   最后活动时间同时写进 localStorage，同一浏览器的各标签页按其中最近的一次判断空闲：
 *   只开着不用的标签页不会因为「自己没操作」把正在使用的标签页登出。
 * - 定时检查（每分钟一次；超时或 token 有效期很短时按其 1/4，至少 5 秒）：
 *     超时开启且距最后活动已满超时时长 → onTimeout（登出）
 *     token 剩余有效期不足 max(有效期×20%, min(5 分钟, 有效期的一半))，并且
 *       超时开启时：按最后活动算出的空闲截止时刻晚于 token 到期时刻（否则空闲退出先到，让 token 自然过期）
 *       超时关闭时：拿到这个 token 之后有过活动
 *     → onRefresh（续期）
 * - token 的到期时刻由调用方按「收到 token 时的本机时间 + 有效期（exp - iat）」算好再传进来，
 *   不直接拿本机时钟比对服务器签发的 exp，本机时钟不准也不影响。
 */

const ACTIVITY_EVENTS = ['mousemove', 'mousedown', 'keydown', 'wheel', 'touchstart', 'click']
const MAX_CHECK_INTERVAL_MS = 60_000
const MIN_CHECK_INTERVAL_MS = 5_000
// 各标签页共享的最后活动时间（Unix ms）；鼠标移动很频繁，写入至少间隔这么久
const ACTIVITY_KEY = 'last_activity_at'
const ACTIVITY_WRITE_INTERVAL_MS = 5_000

let _running = false
let _timeoutMs = 0           // 0 = 超时关闭（不做空闲检测，只续期）
let _issuedAt = 0            // 收到当前 token 时的本机时间（Unix ms）
let _expiresAt = 0           // 当前 token 在本机时钟上的到期时刻（Unix ms），0 表示不续期
let _lastActive = 0
let _lastWritten = 0
let _timer = null
let _refreshing = false
let _onTimeout = null
let _onRefresh = null

function _readSharedActivity() {
  try {
    return Number(localStorage.getItem(ACTIVITY_KEY)) || 0
  } catch {
    return 0
  }
}

function _writeSharedActivity(now) {
  _lastWritten = now
  try {
    localStorage.setItem(ACTIVITY_KEY, String(now))
  } catch {
    // 存不了（如隐私模式配额为 0）：只按本标签页的活动判断
  }
}

function _recordActivity() {
  const now = Date.now()
  _lastActive = now
  if (now - _lastWritten >= ACTIVITY_WRITE_INTERVAL_MS) _writeSharedActivity(now)
}

// 本标签页与其他标签页里最近的一次活动（未来时刻的值来自被调过的时钟，不采用）
function _latestActivity(now) {
  const shared = _readSharedActivity()
  return Math.max(_lastActive, shared <= now ? shared : 0)
}

function _intervalMs() {
  const spans = [MAX_CHECK_INTERVAL_MS]
  if (_timeoutMs > 0) spans.push(_timeoutMs / 4)
  if (_expiresAt > _issuedAt) spans.push((_expiresAt - _issuedAt) / 4)
  return Math.max(MIN_CHECK_INTERVAL_MS, Math.min(...spans))
}

function _schedule() {
  if (_timer) clearTimeout(_timer)
  _timer = setTimeout(_check, _intervalMs())
}

function _shouldRefresh(now, lastActive) {
  if (_refreshing || _expiresAt <= 0) return false
  const lifetimeMs = Math.max(_expiresAt - _issuedAt, 0)
  const threshold = Math.max(lifetimeMs * 0.2, Math.min(5 * 60_000, lifetimeMs / 2))
  if (_expiresAt - now > threshold) return false
  return _timeoutMs > 0 ? lastActive + _timeoutMs > _expiresAt : lastActive > _issuedAt
}

async function _check() {
  _timer = null
  if (!_running) return
  const now = Date.now()
  const lastActive = _latestActivity(now)

  if (_timeoutMs > 0 && now - lastActive >= _timeoutMs) {
    _onTimeout?.()
    return
  }

  if (_shouldRefresh(now, lastActive)) {
    _refreshing = true
    try {
      await _onRefresh?.()
    } finally {
      _refreshing = false
    }
  }
  if (_running && !_timer) _schedule()
}

function _installListeners() {
  ACTIVITY_EVENTS.forEach((e) => window.addEventListener(e, _recordActivity, { passive: true }))
  window.addEventListener('scroll', _recordActivity, { passive: true, capture: true })
}

function _removeListeners() {
  ACTIVITY_EVENTS.forEach((e) => window.removeEventListener(e, _recordActivity))
  window.removeEventListener('scroll', _recordActivity, { capture: true })
}

export const sessionTimeout = {
  /**
   * 启动监控（已在运行时先停掉重来）
   * @param {number} timeoutMinutes - 空闲超时分钟数，0 表示超时关闭（仍会续期）
   * @param {{ issuedAt: number, expiresAt: number }} token - 当前 token 的本机签收时刻与到期时刻（Unix ms）
   * @param {Function} onTimeout - 空闲超时回调（登出）
   * @param {Function} onRefresh - 需要续期时回调（返回 Promise，完成前不会重复调用）
   */
  start(timeoutMinutes, token, onTimeout, onRefresh) {
    this.stop()
    _running = true
    _onTimeout = onTimeout
    _onRefresh = onRefresh
    _timeoutMs = timeoutMinutes > 0 ? timeoutMinutes * 60_000 : 0
    _issuedAt = token?.issuedAt || 0
    _expiresAt = token?.expiresAt || 0
    _lastActive = Date.now()
    _writeSharedActivity(_lastActive)
    _installListeners()
    _schedule()
  },

  /** 停止监控并清理 */
  stop() {
    _running = false
    if (_timer) {
      clearTimeout(_timer)
      _timer = null
    }
    _removeListeners()
    _timeoutMs = 0
    _issuedAt = 0
    _expiresAt = 0
    _onTimeout = null
    _onRefresh = null
  },

  /** 换了 token（本页续期，或其他标签页续期后同步过来）：按新 token 的时刻计算续期 */
  setToken(token) {
    if (!_running) return
    _issuedAt = token?.issuedAt || 0
    _expiresAt = token?.expiresAt || 0
    _schedule()
  },

  /** 管理员改了超时设置、本页重新取到用户信息后调用：按新时长判断空闲 */
  setTimeoutMinutes(timeoutMinutes) {
    if (!_running) return
    _timeoutMs = timeoutMinutes > 0 ? timeoutMinutes * 60_000 : 0
    _schedule()
  },
}
