<script lang="ts">
	// 把文案里「地名 + 发布/已发 + 灾害 + 颜色 + 色预警信号」中的地名段，
	// 按该条预警的颜色加粗着色。覆盖两种写法：
	//   建议相城区、姑苏区发布暴雨黄色预警信号
	//   目前我市周边无锡、江阴已发暴雨黄色预警信号
	// 识别不到就原样输出，绝不改动文字本身。
	export let line: string;
	export let className: string = '';

	type Token = { text: string; color: string };

	// 预警信号标准色（与气象预警信号配色一致）
	const COLOR_HEX: Record<string, string> = {
		蓝: '#2567FC',
		黄: '#FFFE02',
		橙: '#F07911',
		红: '#DA2828'
	};

	const PATTERN = /([\u4e00-\u9fa5、]+?)(发布|已发)([\u4e00-\u9fa5]{0,6}?)([蓝黄橙红])色预警信号/g;
	// 地名段前面可能粘着的引导词，要还原成普通文字、不参与着色
	const LEADS = ['目前我市及周边', '目前我市周边', '我市周边', '建议', '周边', '目前'];

	const tokenize = (text: string): Token[] => {
		const tokens: Token[] = [];
		let last = 0;
		for (const m of text.matchAll(PATTERN)) {
			const start = m.index ?? 0;
			let names = m[1];
			let lead = '';
			for (const p of LEADS) {
				if (names.startsWith(p)) {
					lead = p;
					names = names.slice(p.length);
					break;
				}
			}
			const head = text.slice(last, start) + lead;
			if (head) tokens.push({ text: head, color: '' });
			if (names) tokens.push({ text: names, color: m[4] });
			tokens.push({ text: `${m[2]}${m[3]}${m[4]}色预警信号`, color: '' });
			last = start + m[0].length;
		}
		if (last < text.length) tokens.push({ text: text.slice(last), color: '' });
		return tokens;
	};

	$: tokens = tokenize(line ?? '');
</script>

<span class={className}>{#each tokens as t}{#if t.color}<span
			class="font-semibold"
			style="color: {COLOR_HEX[t.color] ?? 'inherit'}">{t.text}</span
		>{:else}{t.text}{/if}{/each}</span
>
