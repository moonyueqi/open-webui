<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { marked } from 'marked';

	import { getContext, tick, createEventDispatcher } from 'svelte';
	import { blur, fade } from 'svelte/transition';


	const dispatch = createEventDispatcher();

	import { getChatList } from '$lib/apis/chats';
	import { updateFolderById } from '$lib/apis/folders';

	import {
		config,
		user,
		models as _models,
		temporaryChatEnabled,
		selectedFolder,
		chats,
		currentChatPage,
		tools
	} from '$lib/stores';
	import { getTools } from '$lib/apis/tools';
	import { sanitizeResponseContent, extractCurlyBraceWords } from '$lib/utils';
	import { WEBUI_API_BASE_URL, WEBUI_BASE_URL, APP_NAME } from '$lib/constants';

	import Suggestions from './Suggestions.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import MessageInput from './MessageInput.svelte';
	import FolderPlaceholder from './Placeholder/FolderPlaceholder.svelte';
	import FolderTitle from './Placeholder/FolderTitle.svelte';
	import QuickActions, {
		matchJxForecastToolIds,
		type QuickAction
	} from './Placeholder/QuickActions.svelte';

	const i18n = getContext('i18n');

	export let createMessagePair: Function;
	export let stopResponse: Function;

	export let autoScroll = false;

	export let atSelectedModel: Model | undefined;
	export let selectedModels: [''];

	export let history;

	export let prompt = '';
	export let files = [];
	export let messageInput = null;

	export let selectedToolIds = [];
	export let selectedFilterIds = [];

	export let showCommands = false;

	export let imageGenerationEnabled = false;
	export let codeInterpreterEnabled = false;
	export let webSearchEnabled = false;

	export let onUpload: Function = (e) => {};
	export let onSelect = (e) => {};
	export let onChange = (e) => {};

	export let toolServers = [];

	export let dragged = false;

	let models = [];
	let selectedModelIdx = 0;

	let sloganMissing = false;

	$: if (selectedModels.length > 0) {
		selectedModelIdx = models.length - 1;
	}

	$: models = selectedModels.map((id) => $_models.find((m) => m.id === id));

	const resolveQuickActionToolIds = async (action: QuickAction) => {
		const toolIds = [...(action.toolIds ?? [])];
		if (!action.attachForecastTool) {
			return toolIds;
		}

		let toolList = $tools;
		let forecastToolIds = matchJxForecastToolIds(toolList);
		if (!toolList || forecastToolIds.length === 0) {
			toolList = await getTools(localStorage.token);
			tools.set(toolList);
			forecastToolIds = matchJxForecastToolIds(toolList);
		}
		if (forecastToolIds.length === 0) {
			toast.error('未找到「嘉兴预报结论查询」工具，请先在工作空间导入该工具');
		}
		return [...toolIds, ...forecastToolIds];
	};

	// 常用功能卡片：点击后自动勾选对应工具，并把提问发送给模型
	const quickActionHandler = async (action: QuickAction) => {
		const toolIds = await resolveQuickActionToolIds(action);
		if (toolIds.length) {
			selectedToolIds = [...new Set([...selectedToolIds, ...toolIds])];
		}
		await tick();
		dispatch('submit', action.prompt);
	};
</script>

<div class="relative flex min-h-0 w-full flex-1 flex-col overflow-hidden">
	<div class="relative z-10 flex min-h-0 w-full flex-1 flex-col overflow-y-auto">
		<div class="m-auto w-full max-w-6xl px-2 @2xl:px-20 py-6 text-center animate-fade-in">
			{#if $temporaryChatEnabled}
				<Tooltip
					content={$i18n.t(
						"This chat won't appear in history and your messages will not be saved."
					)}
					className="w-full flex justify-center mb-0.5"
					placement="top"
				>
					<div class="flex items-center gap-2 text-gray-500 text-base my-2 w-fit">
						<EyeSlash strokeWidth="2.5" className="size-4" />{$i18n.t('Temporary Chat')}
					</div>
				</Tooltip>
			{/if}

			<div
				class="w-full text-3xl text-gray-800 dark:text-gray-100 text-center flex items-center gap-4 font-primary"
			>
				<div class="w-full flex flex-col justify-center items-center">
					{#if $selectedFolder}
						<FolderTitle
							folder={$selectedFolder}
							onUpdate={async (folder) => {
								await chats.set(await getChatList(localStorage.token, $currentChatPage));
								currentChatPage.set(1);
							}}
							onDelete={async () => {
								await chats.set(await getChatList(localStorage.token, $currentChatPage));
								currentChatPage.set(1);

								selectedFolder.set(null);
							}}
						/>
					{:else}
						<div class="flex items-center gap-3 px-2 sm:gap-3.5" in:fade={{ duration: 120 }}>
							<img
								src="{WEBUI_BASE_URL}/static/mascot-hero.png?v=1"
								class="h-28 w-auto shrink-0 object-contain select-none sm:h-36"
								alt="小嘉"
								draggable="false"
							/>
							<div class="text-left">
								<div
									class="text-lg font-medium tracking-[0.14em] text-nanhu-700 dark:text-nanhu-300"
								>
									嘉兴市气象台
								</div>
								<div class="mt-1 text-lg @sm:text-xl font-medium leading-snug text-gray-900 dark:text-gray-50">
									{#if APP_NAME.includes('・')}
										{@const [brandHead, ...brandRest] = APP_NAME.split('・')}
										我是<span>{brandHead}</span><span
											aria-hidden="true"
											class="mx-1.5 inline-block size-1.5 -translate-y-px rounded-full bg-hongchuan-500 align-middle @sm:mx-2 @sm:size-2"
										></span><span>{brandRest.join('·')}</span>，很高兴见到您！
									{:else}
										我是{APP_NAME}，很高兴见到您！
									{/if}
								</div>
							</div>
						</div>
					{/if}

					<div class="text-base font-normal @md:max-w-4xl w-full py-3 {atSelectedModel ? 'mt-2' : ''}">
						<MessageInput
							bind:this={messageInput}
							{history}
							{selectedModels}
							bind:files
							bind:prompt
							bind:autoScroll
							bind:selectedToolIds
							bind:selectedFilterIds
							bind:imageGenerationEnabled
							bind:codeInterpreterEnabled
							bind:webSearchEnabled
							bind:atSelectedModel
							bind:showCommands
							bind:dragged
							{toolServers}
							{stopResponse}
							{createMessagePair}
							placeholder={$i18n.t('How can I help you today?')}
							{onChange}
							{onUpload}
							on:submit={(e) => {
								dispatch('submit', e.detail);
							}}
						/>
					</div>
				</div>
			</div>

			{#if $selectedFolder}
				<div
					class="mx-auto px-4 md:max-w-3xl md:px-6 font-primary min-h-62"
					in:fade={{ duration: 200, delay: 200 }}
				>
					<FolderPlaceholder folder={$selectedFolder} />
				</div>
			{:else}
				<div class="mx-auto w-full px-2.5 @md:max-w-4xl font-primary" in:fade={{ duration: 200, delay: 80 }}>
					<QuickActions onSelect={quickActionHandler} />
					<!-- 暂时禁用首页建议功能，后续重做为面向气象预报员的场景化建议
					<Suggestions
						suggestionPrompts={atSelectedModel?.info?.meta?.suggestion_prompts ??
							models[selectedModelIdx]?.info?.meta?.suggestion_prompts ??
							$config?.default_prompt_suggestions ??
							[]}
						inputValue={prompt}
						{onSelect}
					/>
					-->
				</div>
			{/if}
		</div>
	</div>

	<!-- 口号放在文档流底部。外层面板 md:py-2 会裁掉会话区约 16px，故桌面端多留一截 -->
	{#if !$selectedFolder}
		<div
			class="relative z-10 flex shrink-0 items-center justify-center px-4 pb-4 pt-2 md:pb-7"
			in:fade={{ duration: 200, delay: 120 }}
		>
			{#if sloganMissing}
				<div
					class="flex items-center gap-2 text-[15px] font-medium tracking-[0.18em] text-[#8d3a32] dark:text-[#e7c3a2]"
				>
					<span>红船起航地</span>
					<span
						class="rounded-sm bg-hongchuan-600 px-1.5 py-0.5 text-[15px] tracking-[0.12em] text-white"
						>嘉兴</span
					>
					<span>醉江南</span>
				</div>
			{:else}
				<img
					src="{WEBUI_BASE_URL}/static/jiaxing-slogan.png"
					class="h-8 w-auto object-contain opacity-90 sm:h-9 dark:hidden"
					alt="红船起航地 · 嘉兴 · 醉江南"
					draggable="false"
					on:error={() => (sloganMissing = true)}
				/>
				<img
					src="{WEBUI_BASE_URL}/static/jiaxing-slogan-dark.png"
					class="hidden h-8 w-auto object-contain opacity-80 sm:h-9 dark:block"
					alt="红船起航地 · 嘉兴 · 醉江南"
					draggable="false"
					on:error={() => (sloganMissing = true)}
				/>
			{/if}
		</div>
	{/if}
</div>

<style>
	@keyframes fadeIn {
		from {
			opacity: 0;
			transform: translateY(10px);
		}
		to {
			opacity: 1;
			transform: translateY(0);
		}
	}

	:global(.animate-fade-in) {
		animation: fadeIn 0.4s ease-out;
	}

</style>
