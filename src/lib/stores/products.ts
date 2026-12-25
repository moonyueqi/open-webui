import { derived, writable } from 'svelte/store';
import { getProductsSummary, type ProductKind } from '$lib/apis/products';

/**
 * 「短临提醒 / 实况监测」侧边栏未读提示。
 *
 * 规则：轮询到的最新期次编号与「已读编号」不一致即为未读；打开对应页面（ProductBrowser
 * 呈现出那一期）时记为已读。已读编号存 localStorage，所以刷新/重开浏览器后红点仍在，
 * 直到真正点开看过为止。用户停留在页面上时页面本身会自动跟随最新一期并随即记为已读，
 * 所以不会给正在看的栏目挂红点。
 *
 * 已读状态按用户 id 分开存：同一台机器上多个账号轮流登录时，各人的未读互不影响。
 * 因此模块加载时不读 localStorage（那时还不知道是哪个用户），要等 setProductUser。
 */

const storageKey = (userId: string) => `productSeenIds:${userId}`;

const loadSeen = (userId: string): Record<string, string> => {
	if (typeof localStorage === 'undefined') return {};
	try {
		const raw = localStorage.getItem(storageKey(userId));
		return raw ? JSON.parse(raw) : {};
	} catch (e) {
		console.error('failed to parse productSeenIds', e);
		return {};
	}
};

export const productLatestIds = writable<Record<string, string>>({});
export const productSeenIds = writable<Record<string, string>>({});

let currentUserId: string | null = null;

productSeenIds.subscribe((value) => {
	// 未确定用户前不落盘，避免把状态写到别人（或匿名）的键上
	if (!currentUserId || typeof localStorage === 'undefined') return;
	localStorage.setItem(storageKey(currentUserId), JSON.stringify(value));
});

/** 登录用户确定/切换时调用：载入该用户自己的已读状态 */
export const setProductUser = (userId: string | null) => {
	if (currentUserId === userId) return;
	currentUserId = userId;
	// 换人时先清空最新期次，等下一轮轮询重新建立基线，不沿用上一个人的状态
	productLatestIds.set({});
	productSeenIds.set(userId ? loadSeen(userId) : {});
};

export const productUnread = derived(
	[productLatestIds, productSeenIds],
	([latest, seen]) => {
		const unread: Record<string, boolean> = {};
		for (const [kind, id] of Object.entries(latest)) {
			// 期次编号是 YYYYMMDD_HHMM，可直接按字符串比大小。
			// 用「比已读的新」而不是「与已读不同」：轮询和产品页各自请求后端，
			// 若轮询拿到的是稍旧的一次快照，用 !== 会给正在看的栏目误挂红点；
			// 目录被清理/回滚导致最新期次变旧时同理。
			// seen 未初始化时不算未读：首次使用不该一上来就挂一堆红点。
			unread[kind] = !!id && seen[kind] !== undefined && id > seen[kind];
		}
		return unread;
	}
);

export const setProductLatest = (kind: ProductKind, id: string | null) => {
	if (!id) return;
	productLatestIds.update((s) => (s[kind] === id ? s : { ...s, [kind]: id }));
};

export const markProductSeen = (kind: ProductKind, id: string | null) => {
	if (!id) return;
	productSeenIds.update((s) => (s[kind] === id ? s : { ...s, [kind]: id }));
};

/** 首次拿到某栏目的最新期次时，把它当作已读基线 */
const initSeenBaseline = (latest: Record<string, string>) => {
	productSeenIds.update((seen) => {
		let changed = false;
		const next = { ...seen };
		for (const [kind, id] of Object.entries(latest)) {
			if (id && next[kind] === undefined) {
				next[kind] = id;
				changed = true;
			}
		}
		return changed ? next : seen;
	});
};

export const refreshProductLatest = async (token: string) => {
	const items = await getProductsSummary(token).catch((err) => {
		console.error('refreshProductLatest', err);
		return [];
	});
	if (items.length === 0) return;

	const latest: Record<string, string> = {};
	for (const item of items) {
		if (item.latest_id) latest[item.kind] = item.latest_id;
	}
	initSeenBaseline(latest);
	productLatestIds.set(latest);
};
