<script lang="ts">
	import { WEBUI_BASE_URL } from '$lib/constants';

	// 侧栏底部的南湖红船，透明底，在会话列表和用户栏之间独占一块位置。
	export let className = '';
</script>

<img
	src="{WEBUI_BASE_URL}/static/sidebar-red-boat.png?v=2"
	alt=""
	draggable="false"
	class="pointer-events-none select-none {className}"
/>
