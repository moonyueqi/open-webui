import { WEBUI_API_BASE_URL } from '$lib/constants';

export const createNewSkill = async (token: string, skill: object) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/create`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		},
		body: JSON.stringify({
			...skill
		})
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

export const getSkills = async (token: string = '') => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/`, {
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
		.then((json) => {
			return json;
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

export const getSkillList = async (token: string = '') => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/list`, {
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
		.then((json) => {
			return json;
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

export const getSkillItems = async (
	token: string = '',
	query: string | null = null,
	viewOption: string | null = null,
	page: number | null = null
) => {
	let error = null;

	const searchParams = new URLSearchParams();
	if (query) searchParams.append('query', query);
	if (viewOption) searchParams.append('view_option', viewOption);
	if (page) searchParams.append('page', page.toString());

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/list?${searchParams.toString()}`, {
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
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const exportSkills = async (token: string = '') => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/export`, {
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
		.then((json) => {
			return json;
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

export const getSkillById = async (token: string, id: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/id/${id}`, {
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
		.then((json) => {
			return json;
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

export const updateSkillById = async (token: string, id: string, skill: object) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/id/${id}/update`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		},
		body: JSON.stringify({
			...skill
		})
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

export const updateSkillAccessGrants = async (token: string, id: string, accessGrants: any[]) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/id/${id}/access/update`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		},
		body: JSON.stringify({
			access_grants: accessGrants
		})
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

export const toggleSkillById = async (token: string, id: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/id/${id}/toggle`, {
		method: 'POST',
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
		.then((json) => {
			return json;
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

export const deleteSkillById = async (token: string, id: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/skills/id/${id}/delete`, {
		method: 'DELETE',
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
		.then((json) => {
			return json;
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

////////////////////////////
// Skill packages: files, versions, import / export
////////////////////////////

/** A file of a skill. Binary files carry base64 content. */
export type SkillFile = { path: string; content: string; encoding?: 'base64' };
export type SkillFileSummary = { path: string; size: number; encoding?: 'base64' | null };
export type SkillFileOperation = {
	op: 'put' | 'move' | 'delete';
	path: string;
	content?: string;
	encoding?: 'base64';
	destination?: string;
};
export type SkillExportFormat = 'json' | 'zip' | 'skill';

/**
 * Fetch below /skills. Throws the `detail` of a failed response: a string, or
 * an object such as `{ code: 'version_conflict', message, current_version_id }`.
 */
export const skillRequest = async (token: string, path: string, options: RequestInit = {}) => {
	const response = await fetch(`${WEBUI_API_BASE_URL}/skills${path}`, {
		...options,
		headers: {
			authorization: `Bearer ${token}`,
			...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
			...options.headers
		}
	});
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		throw body?.detail ?? body ?? response.statusText;
	}
	return response;
};

/** Text of whatever a skill request threw. */
export const skillError = (error: unknown): string => {
	if (error instanceof Error) return error.message;
	if (typeof error === 'string') return error;
	const message = (error as { message?: unknown } | null)?.message;
	return typeof message === 'string' ? message : JSON.stringify(error);
};

const skillPath = (id: string) => `/id/${encodeURIComponent(id)}`;
const versionQuery = (versionId?: string | null, extra: Record<string, string> = {}) => {
	const query = new URLSearchParams(extra);
	if (versionId) query.set('version_id', versionId);
	return query.toString();
};

export const getSkillFiles = async (
	token: string,
	id: string,
	versionId?: string | null
): Promise<{ version_id: string | null; files: SkillFileSummary[] }> =>
	(await skillRequest(token, `${skillPath(id)}/files?${versionQuery(versionId)}`)).json();

export const getSkillFile = async (
	token: string,
	id: string,
	path: string,
	versionId?: string | null
): Promise<Blob> =>
	(
		await skillRequest(token, `${skillPath(id)}/files/content?${versionQuery(versionId, { path })}`)
	).blob();

export const getSkillHistory = async (token: string, id: string, page = 1) =>
	(await skillRequest(token, `${skillPath(id)}/history?page=${page}`)).json();

export const getSkillVersion = async (token: string, id: string, versionId: string) =>
	(await skillRequest(token, `${skillPath(id)}/history/${encodeURIComponent(versionId)}`)).json();

export const deleteSkillVersion = async (token: string, id: string, versionId: string) =>
	(
		await skillRequest(token, `${skillPath(id)}/history/${encodeURIComponent(versionId)}`, {
			method: 'DELETE'
		})
	).json();

export const getSkillVersionDiff = async (token: string, id: string, fromId: string, toId: string) =>
	(
		await skillRequest(
			token,
			`${skillPath(id)}/history/diff?${new URLSearchParams({ from_id: fromId, to_id: toId })}`
		)
	).json();

export const getSkillFileDiff = async (
	token: string,
	id: string,
	fromId: string,
	toId: string,
	path: string
) =>
	(
		await skillRequest(
			token,
			`${skillPath(id)}/history/diff/file?${new URLSearchParams({ from_id: fromId, to_id: toId, path })}`
		)
	).json();

/** Make a saved version the current one. `expectedVersionId` is the version the caller last saw. */
export const setSkillVersion = async (
	token: string,
	id: string,
	versionId: string,
	expectedVersionId: string
) =>
	(
		await skillRequest(token, `${skillPath(id)}/update/version`, {
			method: 'POST',
			body: JSON.stringify({ version_id: versionId, expected_version_id: expectedVersionId })
		})
	).json();

export const cloneSkill = async (
	token: string,
	id: string,
	clone: { id: string; name: string; version_id?: string | null; category_id?: string | null }
) =>
	(
		await skillRequest(token, `${skillPath(id)}/clone`, {
			method: 'POST',
			body: JSON.stringify(clone)
		})
	).json();

export const exportSkillBundle = async (
	token: string,
	format: SkillExportFormat,
	ids: string[] = [],
	versionId?: string | null
): Promise<Blob> => {
	const query = new URLSearchParams({ format });
	ids.forEach((id) => query.append('ids', id));
	if (versionId) query.set('version_id', versionId);
	return (await skillRequest(token, `/export?${query}`)).blob();
};

/**
 * Without `decisions`, previews what the files contain. With them (one per
 * previewed skill, in order), saves the chosen skills into `categoryId`.
 */
export const importSkillBundles = async (
	token: string,
	files: File[],
	decisions?: object[],
	categoryId?: string
) => {
	const body = new FormData();
	// A folder upload keeps each file's path below the picked folder.
	files.forEach((file) => body.append('files', file, file.webkitRelativePath || file.name));
	if (decisions) {
		body.append('decisions', JSON.stringify(decisions));
		body.append('category_id', categoryId ?? '');
	}
	return (
		await skillRequest(token, decisions ? '/import' : '/import/preview', { method: 'POST', body })
	).json();
};

/** Download skill packages from a URL for the import preview (admin only). */
export const loadSkillByUrl = async (token: string, url: string) =>
	(
		await skillRequest(token, '/load/url', {
			method: 'POST',
			body: JSON.stringify({ url })
		})
	).json();

export const downloadSkillBlob = (blob: Blob, filename: string) => {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement('a');
	anchor.href = url;
	anchor.download = filename;
	document.body.appendChild(anchor);
	anchor.click();
	anchor.remove();
	setTimeout(() => URL.revokeObjectURL(url), 1000);
};
