/**
 * 认证 API
 */
import request from './request'

export default {
  register(data) {
    return request.post('/auth/register', data)
  },

  login(data) {
    return request.post('/auth/login', data)
  },

  // 获取当前用户信息
  me() {
    return request.get('/auth/me')
  },

  // 刷新 token（在快到期前调用，延续会话）
  refresh() {
    return request.post('/auth/refresh')
  },
}
