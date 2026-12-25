<script lang="ts">
	import DOMPurify from 'dompurify';
	import { marked } from 'marked';

	import { toast } from 'svelte-sonner';

	import { onMount, getContext } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';

	import { getBackendConfig } from '$lib/apis';
	import {
		ldapUserSignIn,
		getSessionUser,
		userSignIn,
		userSignUp,
		updateUserTimezone
	} from '$lib/apis/auths';

	import { WEBUI_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';
	import { WEBUI_NAME, config, user, socket } from '$lib/stores';

	import { generateInitialsImage, canvasPixelTest, getUserTimezone } from '$lib/utils';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import { redirect } from '@sveltejs/kit';

	const i18n = getContext('i18n');

	let loaded = false;
	let signingIn = false;

	let mode = $config?.features.enable_ldap ? 'ldap' : 'signin';

	let form = null;

	let name = '';
	let email = '';
	let password = '';
	let confirmPassword = '';

	let ldapUsername = '';

	const setSessionUser = async (sessionUser, redirectPath: string | null = null) => {
		if (sessionUser) {
			console.log(sessionUser);
			signingIn = true;
			toast.success($i18n.t(`You're now logged in.`));
			if (sessionUser.token) {
				localStorage.token = sessionUser.token;
			}
			$socket.emit('user-join', { auth: { token: sessionUser.token } });
			await user.set(sessionUser);

			if (!redirectPath) {
				redirectPath = $page.url.searchParams.get('redirect') || '/';
			}

			goto(redirectPath);
			localStorage.removeItem('redirectPath');

			await config.set(await getBackendConfig());

			const timezone = getUserTimezone();
			if (sessionUser.token && timezone) {
				updateUserTimezone(sessionUser.token, timezone);
			}
		}
	};

	const signInHandler = async () => {
		const sessionUser = await userSignIn(email, password).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		await setSessionUser(sessionUser);
	};

	const signUpHandler = async () => {
		if ($config?.features?.enable_signup_password_confirmation) {
			if (password !== confirmPassword) {
				toast.error($i18n.t('Passwords do not match.'));
				return;
			}
		}

		const sessionUser = await userSignUp(name, email, password, generateInitialsImage(name)).catch(
			(error) => {
				toast.error(`${error}`);
				return null;
			}
		);

		await setSessionUser(sessionUser);
	};

	const ldapSignInHandler = async () => {
		const sessionUser = await ldapUserSignIn(ldapUsername, password).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		await setSessionUser(sessionUser);
	};

	const validateEmail = (email: string): boolean => {
		const emailRegex =
			/^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z]{2,})+$/;
		return emailRegex.test(email.trim());
	};

	const validatePassword = (password: string): boolean => {
		const hasLetter = /[a-zA-Z]/.test(password);
		const hasDigit = /\d/.test(password);
		return password.length >= 6 && hasLetter && hasDigit;
	};

	const submitHandler = async () => {
		if (mode === 'signup') {
			if (!name.trim()) {
				toast.error($i18n.t('Please enter your name.'));
				return;
			}
		}

		if (mode === 'ldap') {
			if (!ldapUsername.trim()) {
				toast.error($i18n.t('Please enter your username.'));
				return;
			}
		} else {
			if (!email.trim()) {
				toast.error($i18n.t('Please enter your email.'));
				return;
			}
			if (!validateEmail(email)) {
				toast.error($i18n.t('Please enter a valid email address.'));
				return;
			}
		}

		if (!password) {
			toast.error($i18n.t('Please enter your password.'));
			return;
		}

		if (mode === 'signup') {
			if (!validatePassword(password)) {
				toast.error(
					$i18n.t('Password must be at least 6 characters and contain both letters and numbers.')
				);
				return;
			}
		}

		if (mode === 'ldap') {
			await ldapSignInHandler();
		} else if (mode === 'signin') {
			await signInHandler();
		} else {
			await signUpHandler();
		}
	};

	const oauthCallbackHandler = async () => {
		// Get the value of the 'token' cookie
		function getCookie(name) {
			const match = document.cookie.match(
				new RegExp('(?:^|; )' + name.replace(/([.$?*|{}()[\]\\/+^])/g, '\\$1') + '=([^;]*)')
			);
			return match ? decodeURIComponent(match[1]) : null;
		}

		const token = getCookie('token');
		if (!token) {
			return;
		}

		const sessionUser = await getSessionUser(token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (!sessionUser) {
			return;
		}

		localStorage.token = token;
		await setSessionUser(sessionUser, localStorage.getItem('redirectPath') || null);
	};

	onMount(async () => {
		const redirectPath = $page.url.searchParams.get('redirect');
		if ($user !== undefined) {
			goto(redirectPath || '/');
		} else {
			if (redirectPath) {
				localStorage.setItem('redirectPath', redirectPath);
			}
		}

		const error = $page.url.searchParams.get('error');
		if (error) {
			toast.error(error);
		}

		await oauthCallbackHandler();
		form = $page.url.searchParams.get('form');

		loaded = true;

		if (($config?.features.auth_trusted_header ?? false) || $config?.features.auth === false) {
			await signInHandler();
		} else if ($config?.onboarding ?? false) {
			mode = $config?.features.enable_ldap ? 'ldap' : 'signup';
		}
	});
</script>

<svelte:head>
	<title>
		{`${$WEBUI_NAME}`}
	</title>
</svelte:head>

<div
	class="w-full h-screen max-h-[100dvh] relative overflow-hidden bg-[#f5f9f8] dark:bg-[#0d171b]"
	id="auth-page"
>
	<!-- 背景：南湖烟雨 -->
	<div
		class="absolute inset-0 bg-gradient-to-b from-[#f8fbfa] via-[#e7f0ef] to-[#cfe0e0] dark:from-[#0d171b] dark:via-[#112129] dark:to-[#0a181e]"
	></div>
	<div
		class="absolute -top-28 -left-20 size-[30rem] rounded-full bg-nanhu-200/60 dark:bg-nanhu-700/20 blur-3xl"
	></div>
	<div
		class="absolute top-6 -right-24 size-[24rem] rounded-full bg-jiahe-400/25 dark:bg-jiahe-500/10 blur-3xl"
	></div>

	<!-- 剪影：水乡民居 · 烟雨楼 · 石拱桥 · 红船 -->
	<svg
		class="absolute bottom-0 left-0 w-full h-[44vh] min-h-[220px] text-nanhu-700 dark:text-nanhu-300 pointer-events-none select-none"
		viewBox="0 0 1440 400"
		preserveAspectRatio="xMidYMax slice"
		aria-hidden="true"
	>
		<!-- 远景水乡民居（马头墙） -->
		<path
			fill="currentColor"
			opacity="0.1"
			d="M0 300V250h40v-16h32v16h30v-26h32v26h28v-12h44v12h18v18h40v-24h30v24h26v12h-320Z"
		/>
		<path
			fill="currentColor"
			opacity="0.1"
			d="M1120 300v-22h30v-14h34v14h26v-20h30v20h28v10h40v-16h32v16h40v-10h30v10h30v12h-320Z"
		/>

		<!-- 烟雨楼 -->
		<g fill="currentColor" opacity="0.22">
			<rect x="296" y="290" width="128" height="10" rx="2" />
			<rect x="314" y="238" width="92" height="52" />
			<path
				d="M262 250C300 226 334 218 360 218s60 8 98 32l-14-16c-30-22-60-30-84-30s-54 8-84 30Z"
			/>
			<rect x="330" y="186" width="60" height="30" />
			<path
				d="M288 200C316 180 342 174 360 174s44 6 72 26l-12-14c-20-16-42-22-60-22s-40 6-60 22Z"
			/>
			<rect x="356" y="150" width="8" height="18" rx="2" />
			<circle cx="360" cy="148" r="4" />
		</g>
		<!-- 烟雨楼 门窗镂空 -->
		<g fill="#f5f9f8" class="dark:fill-[#0d171b]" opacity="0.6">
			<rect x="328" y="252" width="12" height="28" rx="1" />
			<rect x="354" y="252" width="12" height="38" rx="1" />
			<rect x="380" y="252" width="12" height="28" rx="1" />
			<rect x="344" y="194" width="8" height="14" rx="1" />
			<rect x="368" y="194" width="8" height="14" rx="1" />
		</g>

		<!-- 石拱桥 -->
		<path
			fill="currentColor"
			opacity="0.16"
			d="M520 300h24c40-54 92-72 136-72s96 18 136 72h24v-10c-44-56-104-78-160-78s-116 22-160 78Z"
		/>
		<!-- 红船 -->
		<g>
			<path
				fill="#a7392f"
				class="dark:fill-[#b85244]"
				opacity="0.55"
				d="M940 302c18 18 44 26 80 26h140c40 0 70-10 90-32l-18 4c-18 14-42 20-72 20H1020c-30 0-56-6-72-18Z"
			/>
			<path
				fill="#c4473a"
				class="dark:fill-[#d1665a]"
				opacity="0.55"
				d="M1020 302v-40c22-14 46-20 72-20s50 6 72 20v40Z"
			/>
			<rect
				x="1032"
				y="270"
				width="6"
				height="32"
				fill="#f5f9f8"
				class="dark:fill-[#0d171b]"
				opacity="0.5"
			/>
			<rect
				x="1146"
				y="270"
				width="6"
				height="32"
				fill="#f5f9f8"
				class="dark:fill-[#0d171b]"
				opacity="0.5"
			/>
			<rect
				x="1050"
				y="262"
				width="84"
				height="40"
				rx="2"
				fill="#f5f9f8"
				class="dark:fill-[#0d171b]"
				opacity="0.35"
			/>
			<rect
				x="1088"
				y="214"
				width="4"
				height="52"
				fill="#a7392f"
				class="dark:fill-[#b85244]"
				opacity="0.55"
			/>
		</g>

		<!-- 水面 -->
		<g fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round">
			<path
				opacity="0.22"
				d="M0 322q45-8 90 0t90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0"
			/>
			<path
				opacity="0.16"
				d="M-45 340q45-8 90 0t90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0"
			/>
			<path
				opacity="0.1"
				d="M0 360q45-8 90 0t90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0"
			/>
			<path
				opacity="0.06"
				d="M-45 380q45-8 90 0t90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0 90 0"
			/>
		</g>
	</svg>
	<!-- 水雾 -->
	<div
		class="absolute bottom-0 left-0 w-full h-32 bg-gradient-to-t from-[#cfe0e0]/70 to-transparent dark:from-[#0a181e]/70"
	></div>

	<div class="w-full absolute top-0 left-0 right-0 h-8 drag-region" />

	{#if signingIn}
		<div
			class="fixed inset-0 z-[200] flex items-center justify-center bg-[#f5f9f8] dark:bg-[#0d171b]"
		>
			<img
				crossorigin="anonymous"
				src="{WEBUI_BASE_URL}/static/splash.png"
				class="h-24 w-auto object-contain dark:hidden"
				alt="Logo"
			/>
			<img
				crossorigin="anonymous"
				src="{WEBUI_BASE_URL}/static/splash-dark.png"
				class="h-24 w-auto object-contain hidden dark:block"
				alt="Logo"
			/>
		</div>
	{/if}

	{#if loaded}
		<div
			class="fixed inset-0 w-full flex justify-center font-primary z-50 text-gray-900 dark:text-gray-100 overflow-y-auto"
			id="auth-container"
		>
			<div class="fixed top-6 left-8 z-50">
				<div class="flex items-center space-x-3">
					<img
						crossorigin="anonymous"
						src="{WEBUI_BASE_URL}/static/auth-logo.png"
						class="h-14 w-auto object-contain dark:drop-shadow-[0_0_1.5px_rgba(255,255,255,0.95)]"
						alt="Logo"
					/>
				</div>
			</div>

			<div class="w-full px-6 sm:px-10 min-h-screen flex items-center justify-center">
				<div
					class="w-full max-w-5xl grid grid-cols-1 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,26rem)] gap-10 lg:gap-16 items-center"
				>
					<!-- 品牌文案（宽屏显示） -->
					<div class="hidden lg:flex lg:-translate-x-4 xl:-translate-x-6 flex-col gap-6 text-left">
						<div
							class="inline-flex items-center gap-2.5 text-xs tracking-[0.35em] text-nanhu-700 dark:text-nanhu-300"
						>
							<span class="inline-block size-1.5 rounded-full bg-hongchuan-500"></span>
							禾城气象 · 云知天意
						</div>
						<div class="flex w-fit max-w-full flex-col">
							<div class="relative w-max max-w-full">
								<h1
									class="text-4xl xl:text-[2.75rem] font-semibold leading-tight tracking-tight text-gray-900 dark:text-white"
								>
									{#if $WEBUI_NAME.includes('・')}
										<!-- 把名称中的间隔号渲染为红船红圆点，避免西文字体下间隔号过小且贴字 -->
										{@const [brandHead, ...brandRest] = $WEBUI_NAME.split('・')}
										<span>{brandHead}</span><span
											aria-hidden="true"
											class="inline-block align-middle mx-2.5 xl:mx-3 size-2 xl:size-2.5 -translate-y-1 rounded-full bg-hongchuan-500"
										></span><span>{brandRest.join('·')}</span>
									{:else}
										{$WEBUI_NAME}
									{/if}
								</h1>
								<!-- 与标题同一行，不把下方说明顶下去 -->
								<img
									crossorigin="anonymous"
									src="{WEBUI_BASE_URL}/static/mascot.png?v=4"
									class="pointer-events-none absolute left-full top-1/2 -ml-2 h-32 w-auto -translate-y-1/2 object-contain select-none drop-shadow-[0_10px_16px_rgba(20,60,70,0.18)] xl:h-36"
									alt="小嘉"
									draggable="false"
								/>
							</div>
							<!-- 宽度跟着标题走，不伸到人物脚下 -->
							<p
								class="mt-6 w-0 min-w-full pr-6 text-[15px] leading-relaxed text-gray-600 dark:text-gray-300"
							>
								立足南湖之畔，融合嘉兴本地气象数据与多模态模型能力，为预报员提供预报、预警与服务的全链条智能协作。
							</p>
						</div>
						<div class="flex flex-wrap gap-2">
							{#each ['预报生成', '预警研判', '服务文稿', '知识检索'] as tag}
								<span
									class="px-3 py-1 rounded-full text-xs border border-nanhu-300/60 dark:border-nanhu-600/50 text-nanhu-800 dark:text-nanhu-200 bg-white/50 dark:bg-nanhu-900/30 backdrop-blur-sm"
								>
									{tag}
								</span>
							{/each}
						</div>
					</div>

					<!-- 登录区域 -->
					<div
						class="w-full min-w-0 flex flex-col text-center justify-center items-center lg:justify-self-end"
					>
						{#if ($config?.features.auth_trusted_header ?? false) || $config?.features.auth === false}
							<div
								class="relative overflow-hidden pb-10 w-full sm:max-w-md bg-white/85 dark:bg-gray-900/70 backdrop-blur-md rounded-2xl shadow-[0_24px_60px_-24px_rgba(20,60,70,0.4)] border border-white/70 dark:border-white/10 p-8"
							>
								<div
									class="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-nanhu-600 via-nanhu-400 to-jiahe-400"
								></div>
								<div
									class="flex items-center justify-center gap-3 text-xl sm:text-2xl text-center font-medium dark:text-gray-200"
								>
									<div>
										{$i18n.t('Signing in to {{WEBUI_NAME}}', { WEBUI_NAME: $WEBUI_NAME })}
									</div>

									<div>
										<Spinner className="size-5" />
									</div>
								</div>
							</div>
						{:else}
							<div class="flex flex-col justify-center items-center w-full">
								<div
									class="relative overflow-hidden sm:max-w-md w-full bg-white/85 dark:bg-gray-900/70 backdrop-blur-md rounded-2xl shadow-[0_24px_60px_-24px_rgba(20,60,70,0.4)] border border-white/70 dark:border-white/10 p-8"
								>
									<div
										class="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-nanhu-600 via-nanhu-400 to-jiahe-400"
									></div>
									<!-- 表单标题 -->
									<div class="text-center mb-1">
										<div
											class="lg:hidden text-[11px] tracking-[0.35em] text-nanhu-700 dark:text-nanhu-300 mb-2"
										>
											禾城气象 · 云知天意
										</div>
										<div class="text-xl font-semibold leading-tight text-gray-900 dark:text-white">
											{mode === 'signup' ? '创建账号' : mode === 'ldap' ? 'LDAP 登录' : '账号登录'}
										</div>
										{#if mode === 'signup'}
											<div class="mt-1 text-xs text-gray-500 dark:text-gray-400">
												填写以下信息完成注册
											</div>
										{/if}
										<div
											class="mt-1.5 mx-auto h-px w-10 rounded-full bg-nanhu-400/70 dark:bg-nanhu-500/50"
										></div>
									</div>
									<form
										class="flex flex-col justify-center"
										novalidate
										on:submit={(e) => {
											e.preventDefault();
											submitHandler();
										}}
									>
										<div class="mb-1">
											{#if $config?.onboarding ?? false}{/if}
										</div>

										{#if $config?.features.enable_login_form || $config?.features.enable_ldap || form}
											<div class="flex flex-col mt-4">
												{#if mode === 'signup'}
													<div class="mb-2">
														<label
															for="name"
															class="text-sm font-medium text-left mb-1 block text-gray-700 dark:text-gray-300"
															>{$i18n.t('Name')}</label
														>
														<input
															bind:value={name}
															type="text"
															id="name"
															class="my-0.5 w-full text-sm outline-hidden bg-white/70 dark:bg-gray-800/70 border border-gray-200 dark:border-gray-700 focus:border-nanhu-400 dark:focus:border-nanhu-500 focus:ring-2 focus:ring-nanhu-400/25 transition rounded-lg px-3 py-2 placeholder:text-gray-400 dark:placeholder:text-gray-500 text-gray-800 dark:text-gray-200"
															autocomplete="name"
															placeholder={$i18n.t('Enter Your Full Name')}
														/>
													</div>
												{/if}

												{#if mode === 'ldap'}
													<div class="mb-2">
														<label
															for="username"
															class="text-sm font-medium text-left mb-1 block text-gray-700 dark:text-gray-300"
															>{$i18n.t('Username')}</label
														>
														<input
															bind:value={ldapUsername}
															type="text"
															class="my-0.5 w-full text-sm outline-hidden bg-white/70 dark:bg-gray-800/70 border border-gray-200 dark:border-gray-700 focus:border-nanhu-400 dark:focus:border-nanhu-500 focus:ring-2 focus:ring-nanhu-400/25 transition rounded-lg px-3 py-2 placeholder:text-gray-400 dark:placeholder:text-gray-500 text-gray-800 dark:text-gray-200"
															autocomplete="username"
															name="username"
															id="username"
															placeholder={$i18n.t('Enter Your Username')}
														/>
													</div>
												{:else}
													<div class="mb-2">
														<label
															for="email"
															class="text-sm font-medium text-left mb-1 block text-gray-700 dark:text-gray-300"
															>{$i18n.t('Email')}</label
														>
														<input
															bind:value={email}
															type="text"
															id="email"
															class="my-0.5 w-full text-sm outline-hidden bg-white/70 dark:bg-gray-800/70 border border-gray-200 dark:border-gray-700 focus:border-nanhu-400 dark:focus:border-nanhu-500 focus:ring-2 focus:ring-nanhu-400/25 transition rounded-lg px-3 py-2 placeholder:text-gray-400 dark:placeholder:text-gray-500 text-gray-800 dark:text-gray-200"
															autocomplete="email"
															name="email"
															placeholder={$i18n.t('Enter Your Email')}
														/>
													</div>
												{/if}

												<div>
													<label
														for="password"
														class="text-sm font-medium text-left mb-1 block text-gray-700 dark:text-gray-300"
														>{$i18n.t('Password')}</label
													>
													<SensitiveInput
														bind:value={password}
														type="password"
														id="password"
														outerClassName="flex flex-1 my-0.5 w-full bg-white/70 dark:bg-gray-800/70 border border-gray-200 dark:border-gray-700 focus-within:border-nanhu-400 dark:focus-within:border-nanhu-500 focus-within:ring-2 focus-within:ring-nanhu-400/25 transition rounded-lg px-3 py-2"
														inputClassName="w-full text-sm bg-transparent placeholder:text-gray-400 dark:placeholder:text-gray-500 text-gray-800 dark:text-gray-200 outline-hidden"
														showButtonClassName="pl-1.5 transition bg-transparent text-gray-500 dark:text-gray-400"
														placeholder={$i18n.t('Enter Your Password')}
														autocomplete={mode === 'signup' ? 'new-password' : 'current-password'}
														screenReader={true}
														required={false}
													/>
												</div>

												{#if mode === 'signup' && $config?.features?.enable_signup_password_confirmation}
													<div class="mt-2">
														<label
															for="confirm-password"
															class="text-sm font-medium text-left mb-1 block text-gray-700 dark:text-gray-300"
															>{$i18n.t('Confirm Password')}</label
														>
														<SensitiveInput
															bind:value={confirmPassword}
															type="password"
															id="confirm-password"
															outerClassName="flex flex-1 my-0.5 w-full bg-white/70 dark:bg-gray-800/70 border border-gray-200 dark:border-gray-700 focus-within:border-nanhu-400 dark:focus-within:border-nanhu-500 focus-within:ring-2 focus-within:ring-nanhu-400/25 transition rounded-lg px-3 py-2"
															inputClassName="w-full text-sm bg-transparent placeholder:text-gray-400 dark:placeholder:text-gray-500 text-gray-800 dark:text-gray-200 outline-hidden"
															showButtonClassName="pl-1.5 transition bg-transparent text-gray-500 dark:text-gray-400"
															placeholder={$i18n.t('Confirm Your Password')}
															autocomplete="new-password"
															required={false}
														/>
													</div>
												{/if}
											</div>
										{/if}
										<div class="mt-5">
											{#if $config?.features.enable_login_form || $config?.features.enable_ldap || form}
												{#if mode === 'ldap'}
													<button
														class="bg-gradient-to-r from-nanhu-600 to-nanhu-500 hover:from-nanhu-700 hover:to-nanhu-600 text-white transition w-full rounded-xl font-medium text-sm py-2.5 shadow-md shadow-nanhu-600/25"
														type="submit"
													>
														{$i18n.t('Authenticate')}
													</button>
												{:else}
													<button
														class="bg-gradient-to-r from-nanhu-600 to-nanhu-500 hover:from-nanhu-700 hover:to-nanhu-600 text-white transition w-full rounded-xl font-medium text-sm py-2.5 shadow-md shadow-nanhu-600/25"
														type="submit"
													>
														{mode === 'signin'
															? $i18n.t('Sign in')
															: ($config?.onboarding ?? false)
																? $i18n.t('Create Admin Account')
																: $i18n.t('Create Account')}
													</button>

													{#if $config?.features.enable_signup && !($config?.onboarding ?? false)}
														<div class="mt-4 text-sm text-center text-gray-600 dark:text-gray-400">
															{mode === 'signin'
																? $i18n.t("Don't have an account?")
																: $i18n.t('Already have an account?')}

															<button
																class="font-medium underline underline-offset-2 text-nanhu-600 hover:text-nanhu-700 dark:text-nanhu-300 dark:hover:text-nanhu-200"
																type="button"
																on:click={() => {
																	if (mode === 'signin') {
																		mode = 'signup';
																	} else {
																		mode = 'signin';
																	}
																}}
															>
																{mode === 'signin' ? $i18n.t('Sign up') : $i18n.t('Sign in')}
															</button>
														</div>
													{/if}
												{/if}
											{/if}
										</div>
									</form>

									{#if Object.keys($config?.oauth?.providers ?? {}).length > 0}
										<div class="inline-flex items-center justify-center w-full">
											<hr class="w-32 h-px my-4 border-0 bg-gray-200 dark:bg-gray-700" />
											{#if $config?.features.enable_login_form || $config?.features.enable_ldap || form}
												<span class="px-3 text-sm font-medium text-gray-500 dark:text-gray-400"
													>{$i18n.t('or')}</span
												>
											{/if}

											<hr class="w-32 h-px my-4 border-0 bg-gray-200 dark:bg-gray-700" />
										</div>
										<div class="flex flex-col space-y-2">
											{#if $config?.oauth?.providers?.google}
												<button
													class="flex justify-center items-center bg-white/70 hover:bg-nanhu-50 dark:bg-gray-800/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 dark:hover:text-white transition w-full rounded-full font-medium text-sm py-2.5 border border-gray-200 dark:border-gray-700"
													on:click={() => {
														window.location.href = `${WEBUI_BASE_URL}/oauth/google/login`;
													}}
												>
													<svg
														xmlns="http://www.w3.org/2000/svg"
														viewBox="0 0 48 48"
														class="size-6 mr-3"
														aria-hidden="true"
													>
														<path
															fill="#EA4335"
															d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"
														/><path
															fill="#4285F4"
															d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"
														/><path
															fill="#FBBC05"
															d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"
														/><path
															fill="#34A853"
															d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"
														/><path fill="none" d="M0 0h48v48H0z" />
													</svg>
													<span
														>{$i18n.t('Continue with {{provider}}', { provider: 'Google' })}</span
													>
												</button>
											{/if}
											{#if $config?.oauth?.providers?.microsoft}
												<button
													class="flex justify-center items-center bg-white/70 hover:bg-nanhu-50 dark:bg-gray-800/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 dark:hover:text-white transition w-full rounded-full font-medium text-sm py-2.5 border border-gray-200 dark:border-gray-700"
													on:click={() => {
														window.location.href = `${WEBUI_BASE_URL}/oauth/microsoft/login`;
													}}
												>
													<svg
														xmlns="http://www.w3.org/2000/svg"
														viewBox="0 0 21 21"
														class="size-6 mr-3"
														aria-hidden="true"
													>
														<rect x="1" y="1" width="9" height="9" fill="#f25022" /><rect
															x="1"
															y="11"
															width="9"
															height="9"
															fill="#00a4ef"
														/><rect x="11" y="1" width="9" height="9" fill="#7fba00" /><rect
															x="11"
															y="11"
															width="9"
															height="9"
															fill="#ffb900"
														/>
													</svg>
													<span
														>{$i18n.t('Continue with {{provider}}', {
															provider: 'Microsoft'
														})}</span
													>
												</button>
											{/if}
											{#if $config?.oauth?.providers?.github}
												<button
													class="flex justify-center items-center bg-white/70 hover:bg-nanhu-50 dark:bg-gray-800/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 dark:hover:text-white transition w-full rounded-full font-medium text-sm py-2.5 border border-gray-200 dark:border-gray-700"
													on:click={() => {
														window.location.href = `${WEBUI_BASE_URL}/oauth/github/login`;
													}}
												>
													<svg
														xmlns="http://www.w3.org/2000/svg"
														viewBox="0 0 24 24"
														class="size-6 mr-3"
														aria-hidden="true"
													>
														<path
															fill="currentColor"
															d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.92 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57C20.565 21.795 24 17.31 24 12c0-6.63-5.37-12-12-12z"
														/>
													</svg>
													<span
														>{$i18n.t('Continue with {{provider}}', { provider: 'GitHub' })}</span
													>
												</button>
											{/if}
											{#if $config?.oauth?.providers?.oidc}
												<button
													class="flex justify-center items-center bg-white/70 hover:bg-nanhu-50 dark:bg-gray-800/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 dark:hover:text-white transition w-full rounded-full font-medium text-sm py-2.5 border border-gray-200 dark:border-gray-700"
													on:click={() => {
														window.location.href = `${WEBUI_BASE_URL}/oauth/oidc/login`;
													}}
												>
													<svg
														xmlns="http://www.w3.org/2000/svg"
														fill="none"
														viewBox="0 0 24 24"
														stroke-width="1.5"
														stroke="currentColor"
														class="size-6 mr-3"
														aria-hidden="true"
													>
														<path
															stroke-linecap="round"
															stroke-linejoin="round"
															d="M15.75 5.25a3 3 0 0 1 3 3m3 0a6 6 0 0 1-7.029 5.912c-.563-.097-1.159.026-1.563.43L10.5 17.25H8.25v2.25H6v2.25H2.25v-2.818c0-.597.237-1.17.659-1.591l6.499-6.499c.404-.404.527-1 .43-1.563A6 6 0 1 1 21.75 8.25Z"
														/>
													</svg>

													<span
														>{$i18n.t('Continue with {{provider}}', {
															provider: $config?.oauth?.providers?.oidc ?? 'SSO'
														})}</span
													>
												</button>
											{/if}
											{#if $config?.oauth?.providers?.feishu}
												<button
													class="flex justify-center items-center bg-white/70 hover:bg-nanhu-50 dark:bg-gray-800/70 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 dark:hover:text-white transition w-full rounded-full font-medium text-sm py-2.5 border border-gray-200 dark:border-gray-700"
													on:click={() => {
														window.location.href = `${WEBUI_BASE_URL}/oauth/feishu/login`;
													}}
												>
													<span
														>{$i18n.t('Continue with {{provider}}', { provider: 'Feishu' })}</span
													>
												</button>
											{/if}
										</div>
									{/if}

									{#if $config?.features.enable_ldap && $config?.features.enable_login_form}
										<div class="mt-2">
											<button
												class="flex justify-center items-center text-xs w-full text-center underline text-gray-500 dark:text-gray-400"
												type="button"
												on:click={() => {
													if (mode === 'ldap')
														mode = ($config?.onboarding ?? false) ? 'signup' : 'signin';
													else mode = 'ldap';
												}}
											>
												<span
													>{mode === 'ldap'
														? $i18n.t('Continue with Email')
														: $i18n.t('Continue with LDAP')}</span
												>
											</button>
										</div>
									{/if}
								</div>
								{#if $config?.metadata?.login_footer}
									<div class="max-w-3xl mx-auto mt-4">
										<div class="text-[0.7rem] text-gray-500 dark:text-gray-400 marked">
											{@html DOMPurify.sanitize(marked($config?.metadata?.login_footer))}
										</div>
									</div>
								{/if}
							</div>
						{/if}
					</div>
				</div>
			</div>
		</div>
	{/if}
</div>
