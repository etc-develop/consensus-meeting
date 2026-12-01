export type ItemType = 'proposal' | 'announcement' | 'mixed';

export interface ReferenceMetadata {
	id: number;
	meeting_id: number;
	meeting_title: string;
	meeting_date: string | null;
	item_type: ItemType;
	proposal_code: string | null;
	topic: string;
	start_page: number;
	end_page: number;
	has_media: boolean;
}

export interface ReferencesSplitPayload {
	cited: ReferenceMetadata[];
	uncited?: ReferenceMetadata[];
}

export interface ChatMessage {
	id: string;
	role: 'user' | 'assistant';
	content: string;
	isStreaming?: boolean;
	incomplete?: boolean;
	error?: string;
	citedReferences?: ReferenceMetadata[];
}

export interface MeetingRecord {
	id: number;
	meeting_title: string;
	meeting_date: string | null;
	source_url: string | null;
	total_pages: number;
	status: string;
	review_reason: string | null;
	proposal_count: number;
	discussion_count: number;
	announcement_count: number;
	created_at: string;
}

export interface PaginatedMeetingsResponse {
	items: MeetingRecord[];
	total: number;
	has_more: boolean;
}

export interface SampleQuestionItem {
	id: number;
	meeting_id: number;
	meeting_title: string;
	meeting_date: string | null;
	question: string;
}

export interface PdfViewerTarget {
	mode: 'reference' | 'document';
	refId: number | null;
	meeting_id: number;
	meeting_title: string;
	meeting_date: string | null;
	item_type?: ItemType;
	proposal_code?: string | null;
	start_page: number;
	end_page: number;
	has_media?: boolean;
}

export interface AdminProposalItem {
	id: number;
	meeting_id: number;
	item_type: 'proposal' | 'announcement';
	proposal_code: string | null;
	topic: string;
	description: string | null;
	resolution: string;
	start_page: number;
	end_page: number;
	has_media: boolean;
}
