<script lang="ts">
	import dayjs from 'dayjs';
	import relativeTime from 'dayjs/plugin/relativeTime';
	dayjs.extend(relativeTime);

	import { onMount, tick, getContext } from 'svelte';
	import { DropdownMenu } from 'bits-ui';
	import { v4 as uuidv4 } from 'uuid';

	import { toast } from 'svelte-sonner';
	import { beforeNavigate, goto } from '$app/navigation';
	import { skills } from '$lib/stores';
	import { slugify, parseFrontmatter, formatSkillName } from '$lib/utils';
	import { flyAndScale } from '$lib/utils/transitions';
	import {
		createNewSkill,
		deleteSkillVersion,
		downloadSkillBlob,
		exportSkillBundle,
		getSkillById,
		getSkillHistory,
		getSkills,
		getSkillVersion,
		getSkillVersionDiff,
		getSkillFileDiff,
		setSkillVersion,
		skillError,
		type SkillExportFormat
	} from '$lib/apis/skills';

	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ChevronLeft from '$lib/components/icons/ChevronLeft.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import Check from '$lib/components/icons/Check.svelte';
	import ClockRotateRight from '$lib/components/icons/ClockRotateRight.svelte';
	import Download from '$lib/components/icons/Download.svelte';
	import GarbageBin from '$lib/components/icons/GarbageBin.svelte';
	import SkillFiles from './SkillFiles.svelte';
	import SkillVersionDiff from './SkillVersionDiff.svelte';

	export let onSubmit: Function;
	export let edit = false;
	export let skill: any = null;
	export let clone = false;
	export let disabled = false;
	export let categoryId: string | null = null;
	export let backHref: string = '/workspace/skills';
	export let canExport = false;

	const i18n = getContext('i18n');

	const HISTORY_PAGE_SIZE = 20;

	let loading = false;
	let ready = false;

	let name = '';
	let id = '';
	let description = '';
	// Text of SKILL.md, followed as it is typed.
	let content = '';

	let hasManualEdit = false;
	let hasManualName = false;
	let hasManualDescription = false;
	let isFrontmatterDetected = false;

	let fileEditor: SkillFiles;
	let fileDirty = false;
	let reloadKey = 0;
	let commitMessage = '';

	// The version on screen, and the one the skill currently points at. They
	// differ while an earlier version is being looked at, which is read-only.
	let versionId: string | null = null;
	let currentVersionId: string | null = null;
	let viewedCommitMessage = '';

	let showHistory = false;
	let history: any[] = [];
	let historyPage = 1;
	let historyLoading = false;
	let historyError = '';

	let historyDiff: any = null;
	let comparing = false;
	let conflict = false;

	let showDeleteVersion = false;
	let deleteVersionId: string | null = null;
	let showDiscard = false;
	let discardAction: () => void = () => {};

	// Name and description as last loaded or saved, to tell whether they were edited.
	let baseline = '';

	$: historical = edit && versionId !== currentVersionId;
	$: readOnly = disabled || historical;
	$: dirty = !readOnly && (fileDirty || (!!baseline && baseline !== JSON.stringify([name, description])));

	const remember = () => {
		baseline = JSON.stringify([name, description]);
		fileDirty = false;
	};

	const confirmDiscard = (action: () => void) => {
		if (dirty) {
			discardAction = action;
			showDiscard = true;
		} else {
			action();
		}
	};

	beforeNavigate(({ cancel, willUnload }) => {
		if (!dirty) return;
		// The browser shows its own prompt when the page itself is being left.
		if (willUnload || !window.confirm($i18n.t('Discard unsaved skill changes?'))) {
			cancel();
		}
	});

	$: if (!edit && content) {
		const fm: Record<string, string> = parseFrontmatter(content);
		if (fm.name) {
			isFrontmatterDetected = true;
			if (!hasManualName) {
				name = formatSkillName(fm.name);
			}
			if (!hasManualEdit) {
				id = fm.name;
			}
		} else {
			isFrontmatterDetected = false;
		}
		if (fm.description && !hasManualDescription) {
			description = fm.description;
		}
	} else if (!edit && !content) {
		isFrontmatterDetected = false;
	}

	$: if (!edit && !hasManualEdit && !isFrontmatterDetected) {
		id = name !== '' ? slugify(name) : '';
	}

	function handleIdInput(e: Event) {
		hasManualEdit = true;
	}

	function handleNameInput(e: Event) {
		hasManualName = true;
	}

	function handleDescriptionInput(e: Event) {
		hasManualDescription = true;
	}

	const handleContentChange = (path: string, text: string) => {
		if (path === 'SKILL.md') {
			content = text;
		}
	};

	const submitHandler = async () => {
		if (loading) return;
		if (readOnly) {
			toast.error($i18n.t('You do not have permission to edit this skill.'));
			return;
		}
		if (!content.trim()) {
			toast.error($i18n.t('SKILL.md cannot be empty.'));
			return;
		}
		loading = true;

		try {
			const result = await onSubmit({
				id,
				name,
				description,
				...(edit
					? {
							operations: await fileEditor.getOperations(),
							expected_version_id: currentVersionId,
							commit_message: commitMessage
						}
					: {
							files: await fileEditor.getFiles(),
							is_active: true,
							meta: { tags: [] }
						}),
				category_id: categoryId ?? skill?.category_id ?? null
			});

			if (result) {
				if (result.version_id !== versionId) viewedCommitMessage = commitMessage;
				currentVersionId = result.version_id ?? null;
				versionId = currentVersionId;
				commitMessage = '';
				conflict = false;
				remember();
				if (!edit) {
					// Let `dirty` settle so leaving the page does not ask about unsaved changes.
					await tick();
					await goto(backHref);
				}
			}
		} catch (error) {
			if ((error as any)?.code === 'version_conflict') conflict = true;
			toast.error(skillError(error));
		} finally {
			loading = false;
		}
	};

	const loadHistory = async () => {
		historyLoading = true;
		historyError = '';
		try {
			history = await getSkillHistory(localStorage.token, id, historyPage);
		} catch (error) {
			historyError = skillError(error);
		} finally {
			historyLoading = false;
		}
	};

	const selectVersion = async (selected: string) => {
		try {
			const entry = await getSkillVersion(localStorage.token, id, selected);
			name = entry.snapshot.name;
			description = entry.snapshot.description || '';
			content = entry.snapshot.content || '';
			viewedCommitMessage = entry.commit_message || '';
			versionId = selected;
			historyDiff = null;
			reloadKey += 1;
			remember();
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	const chooseVersion = (selected: string) => {
		showHistory = false;
		if (selected !== versionId) confirmDiscard(() => selectVersion(selected));
	};

	/** Drops every draft and shows the skill as it is on the server now. */
	const reloadLatest = async () => {
		try {
			const latest = await getSkillById(localStorage.token, id);
			currentVersionId = latest.version_id ?? null;
			if (currentVersionId) {
				await selectVersion(currentVersionId);
			}
			conflict = false;
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	const makeCurrent = async () => {
		if (disabled || !historical || loading || !versionId || !currentVersionId) return;
		loading = true;
		try {
			const updated = await setSkillVersion(localStorage.token, id, versionId, currentVersionId);
			currentVersionId = updated.version_id;
			versionId = updated.version_id;
			historyDiff = null;
			remember();
			skills.set(await getSkills(localStorage.token));
			toast.success($i18n.t('This version is now the current one.'));
		} catch (error) {
			if ((error as any)?.code === 'version_conflict') conflict = true;
			toast.error(skillError(error));
		} finally {
			loading = false;
		}
	};

	const compareToCurrent = async () => {
		if (comparing || historyDiff || !versionId || !currentVersionId) return;
		const fromId = versionId;
		const toId = currentVersionId;
		comparing = true;
		try {
			const result = await getSkillVersionDiff(localStorage.token, id, fromId, toId);
			if (versionId === fromId && currentVersionId === toId) {
				historyDiff = { ...result, fromId, toId };
			}
		} catch (error) {
			toast.error(skillError(error));
		} finally {
			comparing = false;
		}
	};

	const deleteVersion = async () => {
		if (disabled || loading || !deleteVersionId || deleteVersionId === currentVersionId) return;
		loading = true;
		try {
			await deleteSkillVersion(localStorage.token, id, deleteVersionId);
			if (versionId === deleteVersionId) await reloadLatest();
			toast.success($i18n.t('Version deleted'));
		} catch (error) {
			toast.error(skillError(error));
		} finally {
			loading = false;
		}
	};

	const exportVersion = async (format: SkillExportFormat) => {
		try {
			const suffix = historical && versionId ? `-${versionId.slice(0, 7)}` : '';
			downloadSkillBlob(
				await exportSkillBundle(localStorage.token, format, [id], historical ? versionId : null),
				`${id}${suffix}.${format}`
			);
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	/** Keeps a draft that can no longer be saved over the skill, as a new skill. */
	const saveAsCopy = async () => {
		if (loading) return;
		loading = true;
		try {
			const suffix = uuidv4().slice(0, 7);
			const copy = await createNewSkill(localStorage.token, {
				id: `${id}-${suffix}`,
				name: `${name} (${suffix})`,
				description,
				files: await fileEditor.getFiles(),
				is_active: true,
				meta: skill?.meta ?? { tags: [] },
				category_id: categoryId ?? skill?.category_id ?? null
			});
			skills.set(await getSkills(localStorage.token));
			remember();
			await tick();
			await goto(`/workspace/skills/edit?id=${encodeURIComponent(copy.id)}`);
		} catch (error) {
			toast.error(skillError(error));
		} finally {
			loading = false;
		}
	};

	onMount(async () => {
		if (skill) {
			name = skill.name || '';
			await tick();
			id = skill.id || '';
			description = skill.description || '';
			content = skill.content || '';
			currentVersionId = skill.version_id ?? null;
			versionId = currentVersionId;

			if (name) hasManualName = true;
			if (description) hasManualDescription = true;
			if (id) hasManualEdit = true;
		}
		remember();
		ready = true;
	});
</script>

<ConfirmDialog
	bind:show={showDiscard}
	title={$i18n.t('Discard unsaved skill changes?')}
	on:confirm={() => {
		remember();
		discardAction();
	}}
/>

<ConfirmDialog
	bind:show={showDeleteVersion}
	title={$i18n.t('Delete this version?')}
	message={$i18n.t('The version will be removed from the history. The current skill is not affected.')}
	on:confirm={deleteVersion}
/>

<div class="flex flex-col justify-between w-full overflow-y-auto h-full">
	<div class="mx-auto w-full md:px-0 h-full">
		<form class="flex flex-col max-h-[100dvh] h-full" on:submit|preventDefault={submitHandler}>
			<div class="flex flex-col flex-1 overflow-auto h-0">
				<!-- Header: Back + Title + Version / Export -->
				<div class="w-full mb-4 flex flex-col gap-1.5 px-1">
					<div class="flex w-full items-center gap-2">
						<Tooltip content={$i18n.t('Back')}>
							<button
								class="shrink-0 p-1.5 rounded-xl text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition-all duration-150"
								aria-label={$i18n.t('Back')}
								on:click={() => {
									goto(backHref);
								}}
								type="button"
							>
								<ChevronLeft strokeWidth="2.5" />
							</button>
						</Tooltip>

						<div class="flex-1 min-w-0">
							<Tooltip content={$i18n.t('e.g. Code Review Guidelines')} placement="top-start">
								<input
									class="w-full text-2xl font-semibold bg-transparent outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-600 tracking-tight"
									type="text"
									placeholder={$i18n.t('Skill Name')}
									aria-label={$i18n.t('Skill Name')}
									bind:value={name}
									on:input={handleNameInput}
									required
									disabled={readOnly}
								/>
							</Tooltip>
						</div>

						<div class="shrink-0 flex items-center gap-2">
							{#if edit && currentVersionId}
								<Dropdown
									bind:show={showHistory}
									on:change={(e) => {
										if (e.detail) {
											historyPage = 1;
											history = [];
											loadHistory();
										}
									}}
								>
									<Tooltip content={$i18n.t('Version History')}>
										<div
											class="bg-gray-50 hover:bg-gray-100 text-black dark:bg-gray-850 dark:hover:bg-gray-800 dark:text-white transition px-2.5 py-1 rounded-full flex gap-1.5 items-center text-sm border border-gray-100 dark:border-gray-800 max-w-[12rem]"
										>
											<ClockRotateRight className="size-3.5 shrink-0" strokeWidth="2" />
											<span class="truncate">
												{historical ? versionId?.slice(0, 7) : $i18n.t('Current version')}
											</span>
											<ChevronDown className="size-3 shrink-0" strokeWidth="2.5" />
										</div>
									</Tooltip>

									<div slot="content">
										<DropdownMenu.Content
											class="w-80 max-w-[calc(100vw-2rem)] max-h-96 overflow-y-auto rounded-2xl px-1 py-1 border border-gray-100 dark:border-gray-800 z-50 bg-white dark:bg-gray-850 dark:text-white shadow-lg"
											sideOffset={4}
											side="bottom"
											align="end"
											transition={flyAndScale}
										>
											{#if historyLoading}
												<div class="flex items-center gap-2 px-3 py-2 text-xs text-gray-500">
													<Spinner className="size-3" />
													{$i18n.t('Loading...')}
												</div>
											{:else if historyError}
												<div class="px-3 py-2 text-xs text-red-500" role="alert">
													{historyError}
													<button type="button" class="ml-2 underline" on:click={loadHistory}>
														{$i18n.t('Retry')}
													</button>
												</div>
											{:else}
												{#each history as entry (entry.id)}
													<DropdownMenu.Item
														class="group select-none flex gap-2 items-center px-3 py-1.5 text-sm cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800 rounded-xl"
														on:click={() => chooseVersion(entry.id)}
													>
														<div class="min-w-0 flex-1">
															<div class="flex items-center gap-1.5">
																<span class="truncate">
																	{entry.commit_message || entry.id.slice(0, 7)}
																</span>
																{#if entry.id === currentVersionId}
																	<span
																		class="shrink-0 text-[10px] font-medium text-amber-600 dark:text-amber-400 bg-amber-50 dark:bg-amber-900/30 px-1.5 py-0.5 rounded-md"
																	>
																		{$i18n.t('Current')}
																	</span>
																{/if}
															</div>
															<div class="text-xs text-gray-400 dark:text-gray-500 truncate">
																<span class="font-mono">{entry.id.slice(0, 7)}</span>
																· {entry.user?.name ?? $i18n.t('Deleted User')}
																· {dayjs(entry.created_at * 1000).fromNow()}
															</div>
														</div>

														{#if entry.id === versionId}
															<Check className="size-4 shrink-0" strokeWidth="2" />
														{/if}
														{#if !disabled && entry.id !== currentVersionId}
															<button
																type="button"
																class="shrink-0 p-1 rounded-lg text-gray-400 hover:text-red-500 hover:bg-black/5 dark:hover:bg-white/5 opacity-0 group-hover:opacity-100 focus:opacity-100 transition"
																aria-label={$i18n.t('Delete this version?')}
																on:click|stopPropagation={() => {
																	deleteVersionId = entry.id;
																	showHistory = false;
																	showDeleteVersion = true;
																}}
															>
																<GarbageBin className="size-3.5" />
															</button>
														{/if}
													</DropdownMenu.Item>
												{:else}
													<div class="px-3 py-2 text-xs text-gray-500">
														{$i18n.t('No more versions')}
													</div>
												{/each}

												{#if historyPage > 1 || history.length === HISTORY_PAGE_SIZE}
													<hr class="border-gray-50 dark:border-gray-850/30 my-1" />
													<div class="flex justify-between px-3 py-1 text-xs text-gray-500">
														<button
															type="button"
															class="hover:text-gray-900 dark:hover:text-white disabled:opacity-40"
															disabled={historyPage === 1}
															on:click={() => {
																historyPage -= 1;
																loadHistory();
															}}
														>
															{$i18n.t('Newer')}
														</button>
														<button
															type="button"
															class="hover:text-gray-900 dark:hover:text-white disabled:opacity-40"
															disabled={history.length < HISTORY_PAGE_SIZE}
															on:click={() => {
																historyPage += 1;
																loadHistory();
															}}
														>
															{$i18n.t('Older')}
														</button>
													</div>
												{/if}
											{/if}
										</DropdownMenu.Content>
									</div>
								</Dropdown>
							{/if}

							{#if edit && canExport}
								<Dropdown>
									<Tooltip content={$i18n.t('Export')}>
										<div
											class="bg-gray-50 hover:bg-gray-100 text-black dark:bg-gray-850 dark:hover:bg-gray-800 dark:text-white transition px-2.5 py-1 rounded-full flex gap-1.5 items-center text-sm border border-gray-100 dark:border-gray-800"
										>
											<Download className="size-3.5" strokeWidth="2" />
											<span class="hidden md:inline">{$i18n.t('Export')}</span>
										</div>
									</Tooltip>

									<div slot="content">
										<DropdownMenu.Content
											class="w-full max-w-[220px] rounded-2xl px-1 py-1 border border-gray-100 dark:border-gray-800 z-50 bg-white dark:bg-gray-850 dark:text-white shadow-lg"
											sideOffset={4}
											side="bottom"
											align="end"
											transition={flyAndScale}
										>
											<DropdownMenu.Item
												class="select-none flex gap-2 items-center px-3 py-1.5 text-sm cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800 rounded-xl"
												on:click={() => exportVersion('skill')}
											>
												<Download />
												<div class="flex items-center">{$i18n.t('Export as .skill')}</div>
											</DropdownMenu.Item>
											<DropdownMenu.Item
												class="select-none flex gap-2 items-center px-3 py-1.5 text-sm cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800 rounded-xl"
												on:click={() => exportVersion('json')}
											>
												<Download />
												<div class="flex items-center">{$i18n.t('Export as JSON')}</div>
											</DropdownMenu.Item>
										</DropdownMenu.Content>
									</div>
								</Dropdown>
							{/if}

							{#if disabled}
								<span
									class="inline-flex items-center gap-1 text-xs font-medium text-amber-600 dark:text-amber-400 bg-amber-50 dark:bg-amber-900/30 border border-amber-200 dark:border-amber-800/50 px-2.5 py-1 rounded-lg"
								>
									<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="currentColor" class="size-3">
										<path d="M8 1a3.5 3.5 0 0 0-3.5 3.5V7A1.5 1.5 0 0 0 3 8.5v4A1.5 1.5 0 0 0 4.5 14h7a1.5 1.5 0 0 0 1.5-1.5v-4A1.5 1.5 0 0 0 11.5 7V4.5A3.5 3.5 0 0 0 8 1Zm2 6V4.5a2 2 0 1 0-4 0V7h4Z" />
									</svg>
									{$i18n.t('Read Only')}
								</span>
							{/if}
						</div>
					</div>

					<!-- ID + Description row, aligned with title via matching back-button placeholder -->
					<div class="flex items-center gap-2">
						<!-- Invisible spacer matching the back button width -->
						<div class="shrink-0 p-1.5 invisible">
							<ChevronLeft strokeWidth="2.5" />
						</div>

						<div class="flex-1 min-w-0 flex gap-3 items-center">
							{#if edit}
								<div class="shrink-0 text-xs font-mono text-gray-400 dark:text-gray-500 bg-gray-100 dark:bg-gray-800 px-2 py-0.5 rounded">
									{id}
								</div>
							{:else}
								<Tooltip
									className="shrink-0"
									content={$i18n.t('e.g. code-review-guidelines')}
									placement="top-start"
								>
									<input
										class="w-40 text-xs font-mono text-gray-500 dark:text-gray-400 bg-gray-50 dark:bg-gray-800/50 border border-gray-200 dark:border-gray-700 outline-hidden rounded-md px-2 py-1 focus:border-blue-400 dark:focus:border-blue-500 focus:ring-1 focus:ring-blue-400/20 transition-all duration-150"
										type="text"
										placeholder={$i18n.t('Skill ID')}
										aria-label={$i18n.t('Skill ID')}
										bind:value={id}
										on:input={handleIdInput}
										required
										disabled={edit}
									/>
								</Tooltip>
							{/if}

							<div class="h-4 w-px bg-gray-200 dark:bg-gray-700" />

							<Tooltip
								className="flex-1 min-w-0"
								content={$i18n.t('e.g. Step-by-step instructions for code reviews')}
								placement="top-start"
							>
								<input
									class="w-full text-sm text-gray-600 dark:text-gray-400 bg-transparent outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-600"
									type="text"
									placeholder={$i18n.t('Skill Description')}
									aria-label={$i18n.t('Skill Description')}
									bind:value={description}
									on:input={handleDescriptionInput}
									disabled={readOnly}
								/>
							</Tooltip>
						</div>
					</div>
				</div>

				{#if conflict}
					<div
						class="mx-1 mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-900/30 border border-amber-200 dark:border-amber-800/50 px-3 py-2 rounded-xl"
						role="alert"
					>
						<span class="mr-auto">
							{$i18n.t('This skill was changed by someone else. Your edits are still here but cannot be saved over it.')}
						</span>
						<button type="button" class="font-medium underline" on:click={() => confirmDiscard(reloadLatest)}>
							{$i18n.t('Load latest version')}
						</button>
						<button type="button" class="font-medium underline" on:click={saveAsCopy}>
							{$i18n.t('Save my edits as a copy')}
						</button>
						<button type="button" class="font-medium underline" on:click={() => (conflict = false)}>
							{$i18n.t('Keep editing')}
						</button>
					</div>
				{/if}

				{#if historical}
					<div
						class="mx-1 mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-900/30 border border-amber-200 dark:border-amber-800/50 px-3 py-2 rounded-xl"
					>
						<span class="mr-auto min-w-0 truncate">
							{$i18n.t('Viewing an earlier version (read only)')}
							<span class="font-mono">{versionId?.slice(0, 7)}</span>
							{#if viewedCommitMessage}· {viewedCommitMessage}{/if}
						</span>
						<button
							type="button"
							class="font-medium underline disabled:opacity-50 inline-flex items-center gap-1"
							disabled={comparing || !!historyDiff}
							on:click={compareToCurrent}
						>
							{#if comparing}<Spinner className="size-3" />{/if}
							{$i18n.t('Compare with current version')}
						</button>
						{#if !disabled}
							<button
								type="button"
								class="font-medium underline disabled:opacity-50"
								disabled={loading}
								on:click={makeCurrent}
							>
								{$i18n.t('Make this the current version')}
							</button>
						{/if}
						<button
							type="button"
							class="font-medium underline"
							on:click={() => currentVersionId && selectVersion(currentVersionId)}
						>
							{$i18n.t('Back to current version')}
						</button>
					</div>
				{/if}

				<!-- Files: tree + editor -->
				<div class="mb-2 flex-1 overflow-auto h-0 px-1">
					<div class="h-full flex flex-col">
						<div
							class="relative bg-white dark:bg-gray-900 rounded-xl border border-gray-200 dark:border-gray-750 flex-1 min-h-0 overflow-hidden flex flex-col shadow-sm"
						>
							{#if historyDiff}
								<SkillVersionDiff
									diff={historyDiff}
									onClose={() => (historyDiff = null)}
									loadFileDiff={(path) =>
										getSkillFileDiff(
											localStorage.token,
											id,
											historyDiff.fromId,
											historyDiff.toId,
											path
										).catch((error) => {
											throw new Error(skillError(error));
										})}
								/>
							{:else if ready}
								<SkillFiles
									bind:this={fileEditor}
									bind:dirty={fileDirty}
									skillId={id}
									remote={edit}
									{versionId}
									{reloadKey}
									initialContent={content}
									initialFiles={skill?.files ?? null}
									{readOnly}
									onContentChange={handleContentChange}
								/>
							{/if}
						</div>
					</div>
				</div>

				<!-- Bottom action bar -->
				<div class="px-1 pb-3 flex items-center justify-between gap-3">
					{#if edit && !readOnly}
						<input
							class="flex-1 min-w-0 text-sm text-gray-600 dark:text-gray-400 bg-transparent outline-hidden placeholder:text-gray-300 dark:placeholder:text-gray-600 px-1"
							type="text"
							placeholder={$i18n.t('Describe this change (optional)')}
							aria-label={$i18n.t('Describe this change (optional)')}
							bind:value={commitMessage}
						/>
					{:else}
						<div class="flex items-center gap-2 text-xs text-gray-400 dark:text-gray-500">
							{#if edit && skill?.id}
								<span class="font-mono">{skill.id}</span>
							{/if}
						</div>
					{/if}

					{#if !readOnly}
						<button
							class="shrink-0 inline-flex items-center gap-2 px-5 py-2 text-sm font-medium bg-black hover:bg-gray-800 text-white dark:bg-white dark:text-black dark:hover:bg-gray-100 transition-all duration-150 rounded-xl shadow-sm hover:shadow active:scale-[0.98]"
							type="submit"
							disabled={loading || !fileEditor}
						>
							{#if loading}
								<Spinner className="size-4" />
							{/if}
							{$i18n.t(edit ? 'Save' : 'Save & Create')}
						</button>
					{/if}
				</div>
			</div>
		</form>
	</div>
</div>
