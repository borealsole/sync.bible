// Internal
import { GBT_ORIGIN, getOfflineBookByKey } from './sources';

/**
 * Offline listening.
 *
 * Audio files from our own CloudFront distribution are saved in two caches,
 * which public/sw.js serves them from (including the byte ranges the audio
 * element asks for when seeking):
 *
 * - Recently played: chapters that have been mostly played are kept
 *   automatically, up to RECENT_LIMIT bytes, removing the oldest first. Skipped
 *   when the browser's data saver is on.
 * - Downloads: whole books the listener chose to download. Kept until they
 *   remove them (or the browser clears its storage).
 *
 * Only files we're licensed to let people keep copies of may be served from
 * GBT_ORIGIN, as this saves them on listeners' devices. See docs/audio.md.
 *
 * The cache names must match public/sw.js, which keeps these caches when the
 * app updates.
 */

export const RECENT_CACHE = 'sync.bible.audio.recent';
export const DOWNLOADS_CACHE = 'sync.bible.audio.downloads';
export const RECENT_LIMIT = 100 * 1000 * 1000;

const AUDIO_PATH = /\/audio\/v1\/(?:OT|NT)\/([^/]+)\/([^/]+)\/\d+\.mp3$/;

let state = {
	supported: false,
	// { [key]: { key, bytes, chapters, complete } } for downloaded books.
	downloads: {},
	// { [key]: { done, total } } while a book is downloading.
	progress: {},
	recentBytes: 0,
	// From navigator.storage.estimate(), when the browser supports it.
	usage: null,
	quota: null,
	error: null,
};
const listeners = new Set();

function setState( changes ) {
	state = { ...state, ...changes };
	listeners.forEach( ( listener ) => listener() );
}

function isSupported() {
	return (
		typeof window !== 'undefined' &&
		'caches' in window &&
		'serviceWorker' in navigator
	);
}

/** Whether a URL is one of ours that can be saved for offline listening */
export function canSaveOffline( url ) {
	return !! url && url.startsWith( GBT_ORIGIN + '/' );
}

/** Whether the browser asked us to use less data */
export function isSavingData() {
	return !! navigator.connection?.saveData;
}

function getBookKey( url ) {
	const match = AUDIO_PATH.exec( new URL( url ).pathname );
	return match ? `${ match[ 1 ] }/${ match[ 2 ] }` : null;
}

// Cached responses carry their size, so totals don't need to read the audio.
function getSize( response ) {
	return parseInt( response?.headers.get( 'content-length' ), 10 ) || 0;
}

async function fetchForCache( url ) {
	const response = await fetch( url, { mode: 'cors' } );
	if ( ! response.ok ) {
		throw new Error( `Couldn't download ${ url } (${ response.status })` );
	}
	const blob = await response.blob();
	return new Response( blob, {
		headers: {
			'Content-Type':
				response.headers.get( 'content-type' ) || 'audio/mpeg',
			'Content-Length': String( blob.size ),
		},
	} );
}

async function getEntries( cacheName ) {
	const cache = await caches.open( cacheName );
	const requests = await cache.keys();
	return Promise.all(
		requests.map( async ( request ) => ( {
			url: request.url,
			bytes: getSize( await cache.match( request ) ),
		} ) )
	);
}

async function refreshStorageEstimate() {
	if ( ! navigator.storage?.estimate ) {
		return;
	}
	try {
		const { usage, quota } = await navigator.storage.estimate();
		setState( { usage, quota } );
	} catch {
		// Not available in this browser.
	}
}

/** Read what's saved, for the offline listening panel */
export async function refresh() {
	if ( ! isSupported() ) {
		return;
	}

	const [ downloaded, recent ] = await Promise.all( [
		getEntries( DOWNLOADS_CACHE ),
		getEntries( RECENT_CACHE ),
	] );

	const downloads = {};
	downloaded.forEach( ( { url, bytes } ) => {
		const key = getBookKey( url );
		if ( ! key ) {
			return; // The book's verse timings.
		}
		downloads[ key ] = downloads[ key ] || {
			key,
			bytes: 0,
			chapters: 0,
			complete: false,
		};
		downloads[ key ].bytes += bytes;
		downloads[ key ].chapters++;
	} );

	await Promise.all(
		Object.values( downloads ).map( async ( download ) => {
			const book = await getOfflineBookByKey( download.key );
			download.complete =
				!! book && download.chapters >= book.urls.length;
		} )
	);

	setState( {
		supported: true,
		downloads,
		recentBytes: recent.reduce( ( total, { bytes } ) => total + bytes, 0 ),
	} );
	await refreshStorageEstimate();
}

/**
 * Keep a chapter that has been played for offline listening, within
 * RECENT_LIMIT. The browser can often answer from its own HTTP cache, as the
 * audio element has just fetched the file.
 *
 * @param {string} url The chapter's audio URL.
 */
export async function rememberPlayedChapter( url ) {
	if ( ! isSupported() || ! canSaveOffline( url ) || isSavingData() ) {
		return;
	}

	try {
		const [ downloads, recent ] = await Promise.all( [
			caches.open( DOWNLOADS_CACHE ),
			caches.open( RECENT_CACHE ),
		] );
		if (
			( await downloads.match( url ) ) ||
			( await recent.match( url ) )
		) {
			return;
		}

		await recent.put( url, await fetchForCache( url ) );

		// Remove the oldest chapters (keys are in the order they were added).
		const entries = await getEntries( RECENT_CACHE );
		let total = entries.reduce( ( sum, { bytes } ) => sum + bytes, 0 );
		for ( const entry of entries ) {
			if ( total <= RECENT_LIMIT ) {
				break;
			}
			await recent.delete( entry.url );
			total -= entry.bytes;
		}
		setState( { recentBytes: total } );
	} catch ( error ) {
		// Not worth interrupting the listener for.
		console.warn( error );
	}
}

let askedToPersist = false;

/**
 * Download a whole book for offline listening.
 *
 * @param {Object} book From getOfflineBook().
 */
export async function downloadBook( book ) {
	if ( ! isSupported() || state.progress[ book.key ] ) {
		return;
	}

	// Ask the browser not to clear downloads when space runs low. It may
	// decide for itself, or ask the listener.
	if ( ! askedToPersist && navigator.storage?.persist ) {
		askedToPersist = true;
		navigator.storage.persist().catch( () => {} );
	}

	const total = book.urls.length;
	const setProgress = ( done ) =>
		setState( {
			error: null,
			progress: { ...state.progress, [ book.key ]: { done, total } },
		} );
	setProgress( 0 );

	try {
		const [ downloads, recent ] = await Promise.all( [
			caches.open( DOWNLOADS_CACHE ),
			caches.open( RECENT_CACHE ),
		] );

		await downloads.put(
			book.timingsUrl,
			await fetchForCache( book.timingsUrl )
		);

		let done = 0;
		for ( const url of book.urls ) {
			if ( ! ( await downloads.match( url ) ) ) {
				// Move a recently played copy rather than downloading it again.
				const played = await recent.match( url );
				if ( played ) {
					await downloads.put( url, played );
					await recent.delete( url );
				} else {
					await downloads.put( url, await fetchForCache( url ) );
				}
			}
			setProgress( ++done );
		}
	} catch ( error ) {
		console.warn( error );
		setState( {
			error: 'The download stopped. Check your connection and try again.',
		} );
	} finally {
		const progress = { ...state.progress };
		delete progress[ book.key ];
		setState( { progress } );
		await refresh();
	}
}

/**
 * Remove a downloaded book.
 *
 * @param {string} key The book's key, e.g. "HEB/Gen".
 */
export async function removeBook( key ) {
	if ( ! isSupported() ) {
		return;
	}

	const downloads = await caches.open( DOWNLOADS_CACHE );
	const [ recordingId, bookCode ] = key.split( '/' );
	const requests = await downloads.keys();
	await Promise.all(
		requests
			.filter(
				( { url } ) =>
					getBookKey( url ) === key ||
					url.endsWith( `/${ recordingId }/${ bookCode }.json` )
			)
			.map( ( request ) => downloads.delete( request ) )
	);
	await refresh();
}

export const offlineAudio = {
	subscribe( listener ) {
		listeners.add( listener );
		return () => listeners.delete( listener );
	},
	getState() {
		return state;
	},
};
