// Vercel Serverless Function - 카카오 로컬 검색 중계 (REST 키를 브라우저에 노출하지 않기 위함)
// Vercel > Settings > Environment Variables 에 KAKAO_REST_KEY 등록 필요
const ALLOWED = ['query', 'category_group_code', 'x', 'y', 'radius', 'sort', 'size', 'page'];

export default async function handler(req, res) {
  // 이 사이트의 화면에서 온 요청만 허용
  const site = req.headers['sec-fetch-site'];
  let ok = site === 'same-origin';
  if (!site) {
    try { ok = new URL(req.headers.referer).host === req.headers.host; } catch (e) { ok = false; }
  }
  // GitHub Actions(fetch_openings.py)는 같은 카카오 키를 알고 있을 때만 허용
  const relay = req.headers['x-relay-key'];
  if (!ok && relay && process.env.KAKAO_REST_KEY) ok = relay === process.env.KAKAO_REST_KEY.trim();
  if (!ok) { res.status(403).json({ message: '허용되지 않은 요청' }); return; }

  const key = (process.env.KAKAO_REST_KEY || '').trim();
  if (!key) { res.status(500).json({ message: 'Vercel에 KAKAO_REST_KEY가 등록되지 않았습니다' }); return; }

  const type = req.query.type;
  if (!['keyword', 'category', 'address'].includes(type)) { res.status(400).json({ message: 'type 오류' }); return; }
  const qs = new URLSearchParams();
  for (const k of ALLOWED) if (typeof req.query[k] === 'string') qs.set(k, req.query[k]);

  try {
    const r = await fetch(`https://dapi.kakao.com/v2/local/search/${type}.json?${qs}`, {
      headers: { Authorization: `KakaoAK ${key}` },
    });
    const body = await r.json();
    res.setHeader('Cache-Control', r.ok ? 'private, max-age=86400' : 'no-store');
    res.status(r.status).json(body);
  } catch (e) {
    res.status(502).json({ message: '카카오 연결 실패: ' + e.message });
  }
}
