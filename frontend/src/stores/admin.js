/**
 * 管理后台状态管理
 */
import { defineStore } from 'pinia'
import api from '../api'

// 列表每页条数（后端上限 100）
export const PAGE_SIZE = 50

// 翻页请求序号：连点翻页时只采用最后一次请求的结果，晚返回的旧请求直接丢弃
let usersSeq = 0
let filesSeq = 0

export const useAdminStore = defineStore('admin', {
  state: () => ({
    stats: null,
    users: [],
    usersTotal: 0,
    usersSkip: 0,
    inviteBatches: [],
    settings: null,
    // 系统信息；deployInfoFetchedAt 为取到数据的本机时间，用来在页面上继续累加已运行时长
    deployInfo: null,
    deployInfoFetchedAt: 0,
    files: [],
    filesTotal: 0,
    filesSkip: 0,
  }),

  actions: {
    /**
     * 获取统计数据
     */
    async fetchStats() {
      this.stats = await api.admin.stats()
    },

    /**
     * 获取用户列表（分页）；不传 skip 时刷新当前页
     */
    async fetchUsers(skip = this.usersSkip) {
      const seq = ++usersSeq
      let data
      try {
        // 后端返回 { items, total }
        data = await api.admin.users.list(skip, PAGE_SIZE)
      } catch (error) {
        if (seq !== usersSeq) return
        throw error
      }
      if (seq !== usersSeq) return
      this.users = data?.items || []
      this.usersTotal = data?.total || 0
      this.usersSkip = skip
      // 删除后当前页可能空了：退回上一页
      if (this.users.length === 0 && skip > 0) {
        await this.fetchUsers(Math.max(0, skip - PAGE_SIZE))
      }
    },

    /**
     * 用户变更后刷新受影响的数据：统计、用户列表、文件列表（删除用户会带走其文件）
     * 刷新失败不影响已成功的操作
     */
    async _refreshAfterUserChange() {
      await Promise.allSettled([this.fetchStats(), this.fetchUsers(), this.fetchFiles()])
    },

    /**
     * 更新用户配额
     */
    async updateUserQuota(userId, quotaBytes) {
      await api.admin.users.updateQuota(userId, quotaBytes)
      await this.fetchUsers().catch(() => {})
    },

    /**
     * 更新用户状态
     */
    async updateUserStatus(userId, isActive) {
      await api.admin.users.updateStatus(userId, isActive)
      await this._refreshAfterUserChange()
    },

    /**
     * 修改用户角色（仅超管；role 为 'user' 或 'admin'）
     */
    async updateUserRole(userId, role) {
      await api.admin.users.updateRole(userId, role)
      await this.fetchUsers().catch(() => {})
    },

    /**
     * 删除用户
     */
    async deleteUser(userId) {
      await api.admin.users.delete(userId)
      await this._refreshAfterUserChange()
    },

    /**
     * 获取邀请码批次列表（每批带其中全部邀请码）
     */
    async fetchInviteBatches() {
      const data = await api.admin.inviteBatches.list()
      this.inviteBatches = data?.items || []
    },

    /**
     * 生成一批邀请码（data: { count, expires_at, note }），返回新批次
     * 列表刷新失败不影响已生成的结果
     */
    async createInviteBatch(data) {
      const batch = await api.admin.inviteBatches.create(data)
      await this.fetchInviteBatches().catch(() => {})
      return batch
    },

    /**
     * 修改批次备注（空字符串为清空）
     */
    async updateInviteBatchNote(batchId, note) {
      const batch = await api.admin.inviteBatches.updateNote(batchId, note)
      this.inviteBatches = this.inviteBatches.map((b) => (b.id === batchId ? batch : b))
    },

    /**
     * 删除批次里所有未使用的邀请码，返回 { deleted, batch_deleted }
     */
    async deleteUnusedInBatch(batchId) {
      const result = await api.admin.inviteBatches.deleteUnused(batchId)
      await this.fetchInviteBatches().catch(() => {})
      return result
    },

    /**
     * 批量修改邀请码有效期（expiresAt 为 null 表示永久有效）
     */
    async updateInviteExpiry(ids, expiresAt) {
      await api.admin.inviteCodes.updateExpiry(ids, expiresAt)
      await this.fetchInviteBatches().catch(() => {})
    },

    /**
     * 删除单个邀请码；批次删空时后端会一起删除批次，这里同步去掉
     */
    async deleteInviteCode(id) {
      await api.admin.inviteCodes.delete(id)
      this.inviteBatches = this.inviteBatches
        .map((b) => ({ ...b, codes: b.codes.filter((c) => c.id !== id) }))
        .filter((b) => b.codes.length > 0)
    },

    /**
     * 获取系统设置
     */
    async fetchSettings() {
      this.settings = await api.admin.settings.get()
    },

    /**
     * 更新系统设置
     */
    async updateSettings(data) {
      await api.admin.settings.update(data)
      await this.fetchSettings()
    },

    /**
     * 获取系统信息（运行的版本与部署记录）
     */
    async fetchDeployInfo() {
      this.deployInfo = await api.admin.deployInfo()
      this.deployInfoFetchedAt = Date.now()
    },

    /**
     * 修改部署记录的备注（仅超管）；空字符串表示清除
     */
    async updateDeploymentNote(id, note) {
      const record = await api.admin.deployments.updateNote(id, note)
      if (!this.deployInfo) return
      const replace = (item) => (item.id === id ? record : item)
      this.deployInfo = {
        ...this.deployInfo,
        current: this.deployInfo.current && replace(this.deployInfo.current),
        history: this.deployInfo.history.map(replace),
      }
    },

    /**
     * 获取文件元数据列表（分页，仅元数据、无下载入口）；不传 skip 时刷新当前页
     */
    async fetchFiles(skip = this.filesSkip) {
      const seq = ++filesSeq
      let data
      try {
        data = await api.admin.files.list(skip, PAGE_SIZE)
      } catch (error) {
        if (seq !== filesSeq) return
        throw error
      }
      if (seq !== filesSeq) return
      this.files = data?.items || []
      this.filesTotal = data?.total || 0
      this.filesSkip = skip
      if (this.files.length === 0 && skip > 0) {
        await this.fetchFiles(Math.max(0, skip - PAGE_SIZE))
      }
    },
  },
})
