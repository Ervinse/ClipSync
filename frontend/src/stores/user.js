/**
 * 用户状态管理
 */
import { defineStore } from 'pinia'
import api from '../api'
import ws from '../utils/websocket'
// 以下 store 也 import 了本模块（循环引用）：只在函数体内调用 useXxxStore()，模块顶层不调用，ESM 下安全
import { useClipboardStore } from './clipboard'
import { useTextsStore } from './texts'
import { useFilesStore } from './files'
import { useAccessStore } from './access'
import { useAdminStore } from './admin'
import { sessionTimeout } from '../utils/session-timeout'
import { stashDrafts, dropOtherUsersDrafts } from '../utils/unsavedDrafts'

// /auth/me 只在凭证失效（401）或账号被禁用（403）时返回这两个状态码
const isAuthError = (error) => error?.status === 401 || error?.status === 403

const TOKEN_KEY = 'access_token'
// 收到 token 时的本机时间（Unix ms）：本机到期时刻 = 它 + 有效期，与本机时钟准不准无关；刷新页面后仍要用，所以和 token 一起存
const RECEIVED_AT_KEY = 'access_token_received_at'

// 从 JWT 里解出 payload（不验签，签名由后端验；这里只取 sub、exp、iat 供前端判断账号与安排续期）
function decodeToken(token) {
  try {
    return JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))
  } catch {
    return null
  }
}

/** token 在本机时钟上的签收时刻与到期时刻（Unix ms）；解不出 exp 时都为 0（不续期） */
function tokenTimes(token, receivedAt) {
  const payload = decodeToken(token)
  if (typeof payload?.exp !== 'number') return { issuedAt: 0, expiresAt: 0 }
  if (receivedAt > 0 && receivedAt <= Date.now() && typeof payload.iat === 'number' && payload.exp > payload.iat) {
    return { issuedAt: receivedAt, expiresAt: receivedAt + (payload.exp - payload.iat) * 1000 }
  }
  // 没记下签收时间（如本功能上线前登录的）：只能直接按本机时钟比对
  const iat = typeof payload.iat === 'number' ? payload.iat * 1000 : 0
  return { issuedAt: iat, expiresAt: payload.exp * 1000 }
}

function saveToken(token, receivedAt) {
  // 先写签收时间再写 token：其他标签页收到 token 的 storage 事件时，签收时间已经是新的
  localStorage.setItem(RECEIVED_AT_KEY, String(receivedAt))
  localStorage.setItem(TOKEN_KEY, token)
}

function storedReceivedAt() {
  return Number(localStorage.getItem(RECEIVED_AT_KEY)) || 0
}

/** 续期：返回前用户已退出或已换了 token（退出、其他标签页换账号）时丢弃结果，不把登录状态写回去 */
async function refreshToken() {
  const store = useUserStore()
  const sentToken = store.token
  // 以发出请求的时刻为签收时间：算出的到期时刻只会比实际早，不会晚
  const sentAt = Date.now()
  try {
    const data = await api.auth.refresh()
    if (!store.isLoggedIn || store.token !== sentToken) return
    saveToken(data.access_token, sentAt)
    store.applyToken(data.access_token, sentAt)
  } catch {
    // 401 / 禁用 403 由请求拦截器登出；网络错误等下一次检查再试
  }
}

// 会话超时：按 /auth/me 返回的 session_timeout_minutes 启动监控（0 表示超时关闭，只续期）
function startSessionTimeout(store) {
  if (!store.token) return
  sessionTimeout.start(
    store.userInfo?.session_timeout_minutes ?? 0,
    tokenTimes(store.token, storedReceivedAt()),
    () => store.handleAuthLost(),
    refreshToken,
  )
}

export const useUserStore = defineStore('user', {
  state: () => ({
    token: localStorage.getItem(TOKEN_KEY) || null,
    userInfo: null,
    isLoggedIn: false,
    // 启动时连不上服务器（网络错误 / 5xx）的提示；此时 token 保留，不算登出
    connectionError: '',
  }),

  getters: {
    // 是否为管理员
    isAdmin(state) {
      return state.userInfo?.role === 'admin' || state.userInfo?.role === 'superadmin'
    },

    // 是否为超级管理员
    isSuperAdmin(state) {
      return state.userInfo?.role === 'superadmin'
    },

    username(state) {
      return state.userInfo?.username || ''
    },

    // 侧栏是否显示 GitHub 链接：后台系统设置里的开关，随 /auth/me 下发（普通用户读不了后台设置接口）
    showGithubLink(state) {
      return state.userInfo?.show_github_link === true
    },

    quota(state) {
      // 后端 /auth/me 返回 used_bytes（已落盘）与 reserved_bytes（进行中上传占用）；两者都计入配额
      const used = state.userInfo?.used_bytes || 0
      const reserved = state.userInfo?.reserved_bytes || 0
      const total = state.userInfo?.quota_bytes || 0
      return {
        used,
        reserved,
        total,
        percentage: total ? Math.round(((used + reserved) / total) * 100) : 0,
      }
    },
  },

  actions: {
    /**
     * 登录
     */
    async login(credentials) {
      const receivedAt = Date.now()
      const data = await api.auth.login(credentials)
      this.token = data.access_token
      saveToken(data.access_token, receivedAt)

      try {
        await this.fetchUserInfo()
      } catch (error) {
        // 刚拿到的 token 取不到用户信息：不保留半登录状态
        console.error('登录失败:', error)
        this.logout()
        throw error
      }

      dropOtherUsersDrafts(this.userInfo?.id)
      ws.connect(this.token)
      startSessionTimeout(this)
      return true
    },

    /**
     * 注册（注册成功后由页面跳到登录页，不在这里登录）
     */
    register(data) {
      return api.auth.register(data)
    },

    /**
     * 获取用户信息：只有凭证失效 / 账号禁用才登出，网络错误或 5xx 保留 token。
     * 超时设置随之更新：管理员改了超时时长，本页下一次取用户信息后按新时长判断空闲
     */
    async fetchUserInfo() {
      try {
        const data = await api.auth.me()
        this.userInfo = data
        this.isLoggedIn = true
        this.connectionError = ''
        sessionTimeout.setTimeoutMinutes(data.session_timeout_minutes ?? 0)
      } catch (error) {
        console.error('获取用户信息失败:', error)
        if (isAuthError(error)) this.logout()
        throw error
      }
    },

    /**
     * 换上新 token（本页续期，或其他标签页续期后同步过来）：WS 下次重连、续期调度都用它，不断开现有连接
     */
    applyToken(token, receivedAt) {
      this.token = token
      ws.setToken(token)
      sessionTimeout.setToken(tokenTimes(token, receivedAt))
    },

    /**
     * 其他标签页改写了 localStorage 里的 token。同一账号续期：只换 token，返回 true；
     * 登录、登出或换了账号：返回 false，由调用方整页重载（本页的数据与连接都属于旧账号）
     */
    syncTokenFromStorage(newToken) {
      if (!newToken || !this.token || !this.isLoggedIn) return false
      const next = decodeToken(newToken)?.sub
      if (!next || next !== decodeToken(this.token)?.sub) return false
      this.applyToken(newToken, storedReceivedAt())
      return true
    },

    /**
     * 登出：清掉 token、断开 WS，并重置其他 store，避免下一个登录的账号看到上一个账号的数据
     */
    logout() {
      this.token = null
      this.userInfo = null
      this.isLoggedIn = false
      this.connectionError = ''
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem(RECEIVED_AT_KEY)
      sessionTimeout.stop()
      ws.disconnect()

      // 上传循环不能带着已清掉的 token 继续发请求，也不能去碰马上被重置的 store
      useFilesStore().abortUploads()
      for (const store of [useClipboardStore(), useTextsStore(), useFilesStore(), useAccessStore(), useAdminStore()]) {
        store.cleanupWebSocket?.()
        store.$reset()
      }
    },

    /**
     * 凭证失效、会话超时、账号被禁用或踢出：登出并回到登录页（登录页、注册页、快速访问页不跳转，访客不受影响）。
     * 登出前把页面上未保存的修改暂存到本标签页，同一账号重新登录后提示恢复（utils/unsavedDrafts.js）
     */
    handleAuthLost() {
      if (this.isLoggedIn) stashDrafts(this.userInfo?.id)
      this.logout()
      const path = window.location.pathname
      // 登录页、注册页、快速访问页本来就不需要登录：留在原地
      if (path !== '/quick' && path !== '/login' && path !== '/register') {
        // 带上当前页面，重新登录后回到这里
        window.location.href = '/login?redirect=' + encodeURIComponent(path + window.location.search)
      }
    },

    /**
     * WS 握手被拒时浏览器只给 1006，分不清是凭证失效还是服务器不可达：问一次 /auth/me。
     * 401 / 禁用 403 由请求拦截器调 handleAuthLost 处理；其他错误交给 WS 继续退避重连。
     */
    async verifySession() {
      try {
        this.userInfo = await api.auth.me()
      } catch {
        // 见上方注释
      }
    },

    /**
     * 初始化（页面加载时）
     */
    async init() {
      if (!this.token) return
      try {
        await this.fetchUserInfo()
        ws.connect(this.token)
        startSessionTimeout(this)
      } catch (error) {
        if (!isAuthError(error)) {
          this.connectionError = '暂时无法连接服务器，登录状态已保留，请稍后刷新页面'
        }
      }
    },
  },
})

// 已连接后被服务端以 1008 断开（账号被禁用、删除或踢出）：登出并回登录页
ws.on('auth_failed', () => useUserStore().handleAuthLost())
// 连接从未建立就被关闭：可能是握手被拒，确认一次会话是否仍有效
ws.on('handshake_failed', () => useUserStore().verifySession())
