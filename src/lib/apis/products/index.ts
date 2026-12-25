import { WEBUI_API_BASE_URL } from '$lib/constants';

// 与后端 routers/products.py 的 PRODUCT_KINDS 对应
export type ProductKind = 'nowcast' | 'monitor';

export type ProductItem = {
	id: string;
	time: string;
	label: string;
	has_image: boolean;
};

export type ProductDetail = ProductItem & {
	text: string;
};

export type ProductListResponse = {
	kind: string;
	name: string;
	items: ProductItem[];
};

export type ProductSummaryItem = {
	kind: ProductKind;
	name: string;
	latest_id: string | null;
	latest_label: string | null;
};

/** 各产品最新一期的编号，供侧边栏未读提示轮询用（只列目录，很轻量）。 */
export const getProductsSummary = async (token: string): Promise<ProductSummaryItem[]> => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/products/`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res?.items ?? [];
};

export const getProductList = async (
	token: string,
	kind: ProductKind,
	limit: number = 60
): Promise<ProductListResponse> => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/products/${kind}?limit=${limit}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const getProduct = async (
	token: string,
	kind: ProductKind,
	id: string
): Promise<ProductDetail> => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/products/${kind}/${id}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

/** 产品配图（仅短临提醒有）。图片接口同样需要鉴权，故由调用方 fetch 成 blob url。 */
export const getProductImageBlobUrl = async (
	token: string,
	kind: ProductKind,
	id: string
): Promise<string | null> => {
	try {
		const res = await fetch(`${WEBUI_API_BASE_URL}/products/${kind}/${id}/image`, {
			method: 'GET',
			headers: {
				authorization: `Bearer ${token}`
			}
		});
		if (!res.ok) {
			return null;
		}
		return URL.createObjectURL(await res.blob());
	} catch (err) {
		console.error(err);
		return null;
	}
};
