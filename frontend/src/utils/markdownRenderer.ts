import { Marked } from 'marked';
import DOMPurify from 'dompurify';
import katex from 'katex';
import type { ItemType, ReferenceMetadata } from '../types';

const markedInstance = new Marked({
	gfm: true,
	breaks: true,
});

interface MathSegment {
	expr: string;
	displayMode: boolean;
}

function escapeHtml(str: string): string {
	return str
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;');
}

export function formatPageSpan(meta: {
	start_page: number;
	end_page: number;
}): string {
	return meta.start_page === meta.end_page
		? `P.${meta.start_page}`
		: `P.${meta.start_page}-${meta.end_page}`;
}

export function formatItemTypeLabel(itemType: ItemType): string {
	if (itemType === 'announcement') return '宣導';
	if (itemType === 'mixed') return '議題/宣導';
	return '議題';
}

function buildRefButtonHtml(
	refId: number,
	referencesMap: Record<number, ReferenceMetadata>,
): string {
	const meta = referencesMap[refId];
	if (!meta) {
		return `<button type="button" class="ref-pill" data-ref-id="${refId}" title="項目 #${refId}">[REF:${refId}]</button>`;
	}
	const typeText = formatItemTypeLabel(meta.item_type);
	const typeClass =
		meta.item_type === 'announcement'
			? 'ref-pill-type-ann'
			: 'ref-pill-type-prop';
	const shortTitle =
		meta.meeting_title.length > 16
			? `${meta.meeting_title.slice(0, 16)}…`
			: meta.meeting_title;
	const datePrefix = meta.meeting_date
		? `${meta.meeting_date.slice(0, 4)} `
		: '';
	const pageText = formatPageSpan(meta);
	const mediaBadge = meta.has_media
		? `<span class="ref-pill-media">含附圖/表</span>`
		: '';

	return `<button type="button" class="ref-pill" data-ref-id="${meta.id}" title="${escapeHtml(
		`[${typeText}] ${meta.meeting_date ?? ''} ${meta.meeting_title} (${pageText})`,
	)}"><span class="${typeClass}">${typeText}</span>[${escapeHtml(
		`${datePrefix}${shortTitle} ${pageText}`,
	)}]${mediaBadge}</button>`;
}

function wrapBareLatexExpressions(text: string): string {
	const bareSubSupPattern =
		/(?<![\\$A-Za-z0-9])([A-Za-z0-9]+(?:[_^]\{(?:[^{}\n]|\{[^{}\n]*\})+\})+(?:\s*[+\-*/=]\s*[A-Za-z0-9.]+(?:[_^]\{(?:[^{}\n]|\{[^{}\n]*\})+\})*)*)/g;

	let result = text.replace(
		bareSubSupPattern,
		(_m, expr: string) => `$${expr}$`,
	);

	const bareCmdPattern =
		/(?<![\\$])(\\(?:frac\{[^{}\n]+\}\{[^{}\n]+\}|sqrt\{[^{}\n]+\}))/g;
	result = result.replace(bareCmdPattern, (_m, expr: string) => `$${expr}$`);

	return result;
}

function extractMathWithPlaceholders(raw: string): {
	protectedMarkdown: string;
	mathSegments: MathSegment[];
} {
	const codeBlocks: string[] = [];
	const mathSegments: MathSegment[] = [];

	const pushMath = (expr: string, displayMode: boolean): string => {
		const idx = mathSegments.length;
		mathSegments.push({ expr: expr.trim(), displayMode });
		return `@@MATHSEG${idx}END@@`;
	};

	let working = raw.replace(/```[\s\S]*?```|`[^`\n]+`/g, (match) => {
		const idx = codeBlocks.length;
		codeBlocks.push(match);
		return `@@CODEBLK${idx}END@@`;
	});

	// 合併連續重複標註的相同 [REF:12] [REF:12] 為單一 [REF:12]
	working = working.replace(/(\[REF:\s*\d+\s*\])(?:\s*\1)+/gi, '$1');

	working = working.replace(/\\\[([\s\S]+?)\\\]/g, (_m, expr: string) =>
		pushMath(expr, true),
	);
	working = working.replace(/\\\(([^\n]+?)\\\)/g, (_m, expr: string) =>
		pushMath(expr, false),
	);
	working = working.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr: string) =>
		pushMath(expr, true),
	);

	working = working.replace(
		/(?<![\\$])\$(?!\s)([^\n$]+?)(?<!\s)\$(?!\d)/g,
		(fullMatch, expr: string) => {
			const hasRawCjk =
				/[\u4e00-\u9fff]/.test(expr) &&
				!/\\(?:text|mathrm|mathbf|mbox)\s*\{/.test(expr);
			if (hasRawCjk) {
				return fullMatch;
			}
			return pushMath(expr, false);
		},
	);

	working = wrapBareLatexExpressions(working);
	working = working.replace(
		/(?<![\\$])\$(?!\s)([^\n$]+?)(?<!\s)\$(?!\d)/g,
		(_m, expr: string) => pushMath(expr, false),
	);

	working = working.replace(/@@CODEBLK(\d+)END@@/g, (_m, idxStr: string) => {
		const idx = Number.parseInt(idxStr, 10);
		return codeBlocks[idx] ?? '';
	});

	return {
		protectedMarkdown: working,
		mathSegments,
	};
}

export function renderMarkdownWithMathAndRefs(
	rawMarkdown: string,
	referencesMap: Record<number, ReferenceMetadata>,
): string {
	if (!rawMarkdown) return '';

	const { protectedMarkdown, mathSegments } =
		extractMathWithPlaceholders(rawMarkdown);
	const rawHtml = markedInstance.parse(protectedMarkdown) as string;

	// 將 [REF:123] 或 [REF: 123, 124] 轉為膠囊按鈕，並依 (meeting_id, start_page, end_page) 自動去重同位置重複標籤
	const withPills = rawHtml.replace(
		/\[REF:\s*([\d\s,、/]+)\]/gi,
		(_match, group: string) => {
			const rawIds = group
				.split(/[,、/\s]+/)
				.map((s) => Number.parseInt(s.trim(), 10))
				.filter((n) => !Number.isNaN(n));
			if (rawIds.length === 0) return _match;

			const uniqueIds: number[] = [];
			const seenSpanKeys = new Set<string>();
			for (const id of rawIds) {
				const meta = referencesMap[id];
				const key = meta
					? `${meta.meeting_id}:${meta.start_page}:${meta.end_page}`
					: `id:${id}`;
				if (!seenSpanKeys.has(key)) {
					seenSpanKeys.add(key);
					uniqueIds.push(id);
				}
			}
			return uniqueIds
				.map((id) => buildRefButtonHtml(id, referencesMap))
				.join(' ');
		},
	);

	const sanitizedHtml = DOMPurify.sanitize(withPills, {
		ADD_TAGS: ['button'],
		ADD_ATTR: ['data-ref-id', 'type', 'title', 'class'],
	});

	return sanitizedHtml.replace(
		/@@MATHSEG(\d+)END@@/g,
		(_m, idxStr: string) => {
			const idx = Number.parseInt(idxStr, 10);
			const seg = mathSegments[idx];
			if (!seg) return '';
			try {
				return katex.renderToString(seg.expr, {
					displayMode: seg.displayMode,
					throwOnError: false,
					strict: 'ignore',
					trust: false,
				});
			} catch {
				return escapeHtml(seg.expr);
			}
		},
	);
}
