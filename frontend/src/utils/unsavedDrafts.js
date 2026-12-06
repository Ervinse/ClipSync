/**
 * 登录失效时暂存未保存的修改
 *
 * 会话超时、凭证失效（401）、被踢出或禁用时页面直接回到登录页，用户来不及保存。
 * 登出前（stores/user.js 的 handleAuthLost）把各页面登记的未保存修改存进 sessionStorage：
 * 只在本标签页，关掉标签页即清除。同一账号在本标签页重新登录后，对应页面打开时提示恢复；
 * 换了账号登录则直接丢弃，不会让下一个人看到。
 *
 * 页面在挂载时 registerDraftCollector(page, collect)，collect() 返回该页的未保存修改（没有则返回 null），
 * 卸载时调用返回的函数注销；页面载入数据后 takeDrafts(page, userId) 取回并清掉自己的那份。
 * 主动「退出登录」不经过这里：退出前已经让用户确认放弃修改。
 */

const STORAGE_KEY = 'unsaved_drafts'
const collectors = new Map()

export function registerDraftCollector(page, collect) {
  collectors.set(page, collect)
  return () => {
    if (collectors.get(page) === collect) collectors.delete(page)
  }
}

function read() {
  try {
    return JSON.parse(sessionStorage.getItem(STORAGE_KEY) || 'null')
  } catch {
    return null
  }
}

function write(saved) {
  try {
    if (saved && Object.keys(saved.pages).length) sessionStorage.setItem(STORAGE_KEY, JSON.stringify(saved))
    else sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // 隐私模式下 sessionStorage 可能不可用：不暂存
  }
}

/** 登录失效、登出之前调用：收集各页面的未保存修改 */
export function stashDrafts(userId) {
  if (!userId) return
  const pages = {}
  for (const [page, collect] of collectors) {
    try {
      const data = collect()
      if (data) pages[page] = data
    } catch (error) {
      console.error('暂存未保存的修改失败:', error)
    }
  }
  if (Object.keys(pages).length) write({ userId, pages })
}

/** 取回并清掉某个页面暂存的修改；暂存的是别的账号时整份丢弃，返回 null */
export function takeDrafts(page, userId) {
  const saved = read()
  if (!saved?.pages) return null
  if (saved.userId !== userId) {
    write(null)
    return null
  }
  const data = saved.pages[page] ?? null
  delete saved.pages[page]
  write(saved)
  return data
}

/** 登录成功后调用：暂存的是别的账号的修改时立即丢弃 */
export function dropOtherUsersDrafts(userId) {
  const saved = read()
  if (saved && saved.userId !== userId) write(null)
}
