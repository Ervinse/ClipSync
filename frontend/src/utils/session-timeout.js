/**
 * 会话超时管理
 *
 * 工作原理：
 * - 监听用户活动（鼠标移动、点击、键盘、滚轮、触摸），记录最后活跃时间
 * - 每分钟检查一次：
 *     距最后活动超过超时时长 → 调用 onTimeout 回调（登出）
 *     有活动 且 token 剩余有效期不足 20% → 调用 onRefresh 回调（刷新 token）
 * - timeoutMinutes=0 表示超时禁用（不检查空闲）
 */

const ACTIVITY_EVENTS = ['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart', 'click']
const CHECK_INTERVAL_MS = 60_000  // 每分钟检查一次
// 认为"最近有活动"的窗口：距最后活动不超过 5 分钟才触发刷新
const ACTIVE_WINDOW_MS = 5 * 60_000

let _timeoutMs = 0           // 0 = 禁用超时检查
let _tokenExpiresAt = 0      // Unix ms，token 过期时刻
let _lastActive = Date.now()
let _timer = null
let _onTimeout = null
let _onRefresh = null

function _recordActivity() {
  _lastActive = Date.now()
}

function _check() {
  const now = Date.now()

  // 超时检查：超时功能启用时才判断
  if (_timeoutMs > 0 && now - _lastActive >= _timeoutMs) {
    _onTimeout?.()
    return
  }

  // token 刷新：有活动 且 token 快到期时刷新（不活跃时不刷新，让它自然过期）
  if (_tokenExpiresAt > 0 && now < _tokenExpiresAt) {
    const remainMs = _tokenExpiresAt - now
    const totalMs = _timeoutMs > 0 ? _timeoutMs : remainMs  // 超时禁用时用剩余时长估算
    const threshold = Math.max(totalMs * 0.2, 5 * 60_000)
    const userIsActive = now - _lastActive <= ACTIVE_WINDOW_MS
    if (remainMs <= threshold && userIsActive) {
      _onRefresh?.()
    }
  }
}

function _installListeners() {
  ACTIVITY_EVENTS.forEach((e) => window.addEventListener(e, _recordActivity, { passive: true }))
}

function _removeListeners() {
  ACTIVITY_EVENTS.forEach((e) => window.removeEventListener(e, _recordActivity))
}

export const sessionTimeout = {
  /**
   * 启动监控
   * @param {number} timeoutMinutes  - 超时分钟数，0 表示禁用超时检查（仍会刷新 token）
   * @param {number} tokenExpiresAt  - token 过期时刻（Unix ms），0 表示不做刷新
   * @param {Function} onTimeout     - 超时时回调（执行登出）
   * @param {Function} onRefresh     - 快过期且有活动时回调（刷新 token）
   */
  start(timeoutMinutes, tokenExpiresAt, onTimeout, onRefresh) {
    this.stop()

    _timeoutMs = timeoutMinutes > 0 ? timeoutMinutes * 60_000 : 0
    _tokenExpiresAt = tokenExpiresAt || 0
    _lastActive = Date.now()
    _onTimeout = onTimeout
    _onRefresh = onRefresh

    _installListeners()
    _timer = setInterval(_check, CHECK_INTERVAL_MS)
  },

  /** 停止监控并清理 */
  stop() {
    if (_timer) {
      clearInterval(_timer)
      _timer = null
    }
    _removeListeners()
    _timeoutMs = 0
    _tokenExpiresAt = 0
    _onTimeout = null
    _onRefresh = null
  },

  /** 外部通知有活动（如 API 请求成功），重置最后活跃时间 */
  touch() {
    _lastActive = Date.now()
  },

  /** 更新 token 过期时刻（刷新 token 后调用） */
  updateExpiry(tokenExpiresAt) {
    _tokenExpiresAt = tokenExpiresAt || 0
  },
}
