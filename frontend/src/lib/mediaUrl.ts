/** 私有素材 URL（Studio 上传）：形如 /static/generated/p{id}/studio_<32位hex>.<ext>。 */
export function isPrivateMediaUrl(url: string | null | undefined): boolean {
  return /\/static\/generated\/p\d+\/studio_[0-9a-f]{32}\.[a-z0-9]{2,5}(?:[?#]|$)/i.test(String(url || ''))
}

/** 读取私有素材时需随请求携带媒体 Cookie（跨域开发环境尤其需要）；公开素材保持匿名。 */
export function mediaFetchCredentials(url: string): RequestCredentials {
  return isPrivateMediaUrl(url) ? 'include' : 'omit'
}

/** 图片跨域属性：私有素材用 use-credentials 才会带 Cookie，其余保持 anonymous。 */
export function mediaCrossOrigin(url: string): 'anonymous' | 'use-credentials' {
  return isPrivateMediaUrl(url) ? 'use-credentials' : 'anonymous'
}
