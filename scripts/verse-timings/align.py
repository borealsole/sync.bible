"""
Generate verse timings for chapter recordings that don't have them, by
transcribing each chapter with Whisper (word timestamps) and matching the
words against the verse text in public/bibles.

Phase 1 prototype, see docs/audio.md ("Generating verse timings").

    python scripts/verse-timings/align.py \
        --version BSB --audio-dir <dir of BSB_08_Rut_001.mp3 ...> --file-prefix BSB \
        --books Rut,Jhn,Psa:119 --out <output dir>

Writes <out>/<Book>.json in the same format as public/audio-timings/gbt
(an array of chapters, each an array of verse start times in seconds, null
where a verse couldn't be timed) and <out>/report.json with quality figures.
"""

import argparse
import difflib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time

# Book names as used in public/bibles, in canonical order, with their
# openbible.com file codes.
BOOKS = [
	( 'Genesis', 'Gen' ), ( 'Exodus', 'Exo' ), ( 'Leviticus', 'Lev' ), ( 'Numbers', 'Num' ),
	( 'Deuteronomy', 'Deu' ), ( 'Joshua', 'Jos' ), ( 'Judges', 'Jdg' ), ( 'Ruth', 'Rut' ),
	( 'I Samuel', '1Sa' ), ( 'II Samuel', '2Sa' ), ( 'I Kings', '1Ki' ), ( 'II Kings', '2Ki' ),
	( 'I Chronicles', '1Ch' ), ( 'II Chronicles', '2Ch' ), ( 'Ezra', 'Ezr' ), ( 'Nehemiah', 'Neh' ),
	( 'Esther', 'Est' ), ( 'Job', 'Job' ), ( 'Psalms', 'Psa' ), ( 'Proverbs', 'Pro' ),
	( 'Ecclesiastes', 'Ecc' ), ( 'Song of Solomon', 'Sng' ), ( 'Isaiah', 'Isa' ), ( 'Jeremiah', 'Jer' ),
	( 'Lamentations', 'Lam' ), ( 'Ezekiel', 'Ezk' ), ( 'Daniel', 'Dan' ), ( 'Hosea', 'Hos' ),
	( 'Joel', 'Jol' ), ( 'Amos', 'Amo' ), ( 'Obadiah', 'Oba' ), ( 'Jonah', 'Jon' ),
	( 'Micah', 'Mic' ), ( 'Nahum', 'Nam' ), ( 'Habakkuk', 'Hab' ), ( 'Zephaniah', 'Zep' ),
	( 'Haggai', 'Hag' ), ( 'Zechariah', 'Zec' ), ( 'Malachi', 'Mal' ), ( 'Matthew', 'Mat' ),
	( 'Mark', 'Mrk' ), ( 'Luke', 'Luk' ), ( 'John', 'Jhn' ), ( 'Acts', 'Act' ),
	( 'Romans', 'Rom' ), ( 'I Corinthians', '1Co' ), ( 'II Corinthians', '2Co' ), ( 'Galatians', 'Gal' ),
	( 'Ephesians', 'Eph' ), ( 'Philippians', 'Php' ), ( 'Colossians', 'Col' ), ( 'I Thessalonians', '1Th' ),
	( 'II Thessalonians', '2Th' ), ( 'I Timothy', '1Ti' ), ( 'II Timothy', '2Ti' ), ( 'Titus', 'Tts' ),
	( 'Philemon', 'Phm' ), ( 'Hebrews', 'Heb' ), ( 'James', 'Jas' ), ( 'I Peter', '1Pe' ),
	( 'II Peter', '2Pe' ), ( 'I John', '1Jn' ), ( 'II John', '2Jn' ), ( 'III John', '3Jn' ),
	( 'Jude', 'Jud' ), ( 'Revelation of John', 'Rev' ),
]

PUNCTUATION_BEFORE = re.compile( r'^[.,;:!?)\]’”]' )
ONES = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
TENS = 'zero ten twenty thirty forty fifty sixty seventy eighty ninety'.split()


def number_words( n ):
	if n < 20:
		return ONES[ n ]
	if n < 100:
		return TENS[ n // 10 ] + ( '' if n % 10 == 0 else ' ' + ONES[ n % 10 ] )
	if n < 1000:
		rest = n % 100
		return ONES[ n // 100 ] + ' hundred' + ( '' if rest == 0 else ' ' + number_words( rest ) )
	if n < 1000000:
		rest = n % 1000
		return number_words( n // 1000 ) + ' thousand' + ( '' if rest == 0 else ' ' + number_words( rest ) )
	return str( n )


def normalise( text ):
	"""Words for matching: lower case, numbers spelled out, no punctuation."""
	text = re.sub( r'<[^>]+>', ' ', text )
	text = re.sub( r'(\d),(\d{3})', r'\1\2', text )
	text = re.sub( r'\d+', lambda m: ' ' + number_words( int( m.group() ) ) + ' ', text )
	text = text.lower().replace( '’', '' ).replace( "'", '' )
	text = re.sub( r'[^a-z]+', ' ', text )
	return text.split()


def verse_text( verse ):
	"""Plain text for a verse: a string, or a list of [word, strongs, ...] entries."""
	if not verse:
		return ''
	if isinstance( verse, str ):
		return re.sub( r'\s+', ' ', re.sub( r'<[^>]+>', ' ', verse ) ).strip()
	text = ''
	for word in verse:
		value = re.sub( r'<[^>]+>', '', word[ 0 ] ) if word and isinstance( word[ 0 ], str ) else ''
		if not value:
			continue
		text += ( '' if not text or PUNCTUATION_BEFORE.match( value ) else ' ' ) + value
	return text


def transcribe( model, path ):
	segments, info = model.transcribe(
		path, language='en', word_timestamps=True, beam_size=5, condition_on_previous_text=False
	)
	words = []
	for segment in segments:
		for word in segment.words or []:
			for token in normalise( word.word ):
				words.append( ( token, word.start, word.end ) )
	return words, info.duration


def align_chapter( verses, words, duration ):
	"""Verse start times from the transcript words, plus quality figures per verse."""
	ref, ref_verse = [], []
	for index, verse in enumerate( verses ):
		for token in normalise( verse_text( verse ) ):
			ref.append( token )
			ref_verse.append( index )

	hyp = [ token for token, _, _ in words ]
	matcher = difflib.SequenceMatcher( None, ref, hyp, autojunk=False )
	ref_to_hyp = {}
	for block in matcher.get_matching_blocks():
		for k in range( block.size ):
			ref_to_hyp[ block.a + k ] = block.b + k

	starts, coverage = [], []
	position = 0
	for index, verse in enumerate( verses ):
		count = sum( 1 for v in ref_verse if v == index )
		indexes = [ i for i in range( position, position + count ) ]
		position += count
		matched = [ i for i in indexes if i in ref_to_hyp ]
		coverage.append( len( matched ) / count if count else None )
		# The first matched word near the start of the verse, stepping back by
		# an average word length for any unmatched words before it.
		start = None
		for offset, i in enumerate( indexes[ :6 ] ):
			if i in ref_to_hyp:
				start = words[ ref_to_hyp[ i ] ][ 1 ] - offset * 0.3
				break
		starts.append( start )

	# Fill gaps by interpolating between known starts, and keep times increasing.
	known = [ ( i, s ) for i, s in enumerate( starts ) if s is not None ]
	estimated = [ s is None and verses[ i ] for i, s in enumerate( starts ) ]
	for i, s in enumerate( starts ):
		if s is None and verses[ i ]:
			before = [ ( j, t ) for j, t in known if j < i ]
			after = [ ( j, t ) for j, t in known if j > i ]
			if before and after:
				( j0, t0 ), ( j1, t1 ) = before[ -1 ], after[ 0 ]
				starts[ i ] = t0 + ( t1 - t0 ) * ( i - j0 ) / ( j1 - j0 )
	result, previous = [], -1.0
	for s in starts:
		if s is None:
			result.append( None )
			continue
		s = max( s - 0.1, previous + 0.3, 0.0 )
		result.append( round( s, 2 ) )
		previous = s

	# Reading speed per verse (characters per second), to catch implausible spans.
	speeds = []
	timed = [ i for i, s in enumerate( result ) if s is not None ]
	for n, i in enumerate( timed ):
		end = result[ timed[ n + 1 ] ] if n + 1 < len( timed ) else duration
		length = len( verse_text( verses[ i ] ) )
		speeds.append( length / max( end - result[ i ], 0.01 ) if length else None )

	return result, coverage, estimated, speeds, len( ref_to_hyp ) / max( len( ref ), 1 )


def snippet_starts_with_verse( model, audio, start, verse ):
	"""Independent check: transcribe 4 seconds from the start and compare with the verse's first words."""
	with tempfile.TemporaryDirectory() as tmp:
		clip = os.path.join( tmp, 'clip.wav' )
		subprocess.run(
			[ 'ffmpeg', '-v', 'error', '-ss', str( start ), '-t', '4', '-i', audio, '-ac', '1', '-ar', '16000', clip ],
			check=True,
		)
		segments, _ = model.transcribe( clip, language='en', beam_size=5, condition_on_previous_text=False )
		heard = normalise( ' '.join( s.text for s in segments ) )[ :4 ]
	expected = normalise( verse_text( verse ) )[ :3 ]
	ratio = difflib.SequenceMatcher( None, ' '.join( expected ), ' '.join( heard[ :len( expected ) ] ) ).ratio()
	return ratio, ' '.join( heard ), ' '.join( expected )


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument( '--version', required=True, help='Version file in public/bibles, e.g. BSB' )
	parser.add_argument( '--audio-dir', required=True )
	parser.add_argument( '--file-prefix', required=True, help='e.g. BSB for BSB_08_Rut_001.mp3' )
	parser.add_argument( '--file-suffix', default='', help='e.g. _H for BSB_08_Rut_001_H.mp3' )
	parser.add_argument( '--books', required=True, help='Comma separated codes, optionally with chapters: Rut,Jhn,Psa:119' )
	parser.add_argument( '--out', required=True )
	parser.add_argument( '--model', default='small.en' )
	parser.add_argument( '--verify', type=int, default=0, help='Verse starts to re-check per chapter' )
	parser.add_argument( '--bibles', default='public/bibles' )
	args = parser.parse_args()

	from faster_whisper import WhisperModel

	model = WhisperModel( args.model, device='cpu', compute_type='int8', cpu_threads=os.cpu_count() )
	bible = json.load( open( os.path.join( args.bibles, args.version + '.json' ), encoding='utf-8' ) )[ 'books' ]
	codes = { code: ( number, name ) for number, ( name, code ) in enumerate( BOOKS, 1 ) }
	os.makedirs( args.out, exist_ok=True )
	report = []
	random.seed( 1 )

	for spec in args.books.split( ',' ):
		code, _, only = spec.partition( ':' )
		number, name = codes[ code ]
		chapters = bible[ name ]
		wanted = [ int( c ) for c in only.split( '+' ) ] if only else range( 1, len( chapters ) + 1 )
		output_path = os.path.join( args.out, code + '.json' )
		timings = json.load( open( output_path ) ) if os.path.exists( output_path ) else []
		timings += [ None ] * ( len( chapters ) - len( timings ) )

		for chapter in wanted:
			audio = os.path.join(
				args.audio_dir, f'{args.file_prefix}_{number:02d}_{code}_{chapter:03d}{args.file_suffix}.mp3'
			)
			began = time.time()
			words, duration = transcribe( model, audio )
			verses = chapters[ chapter - 1 ]
			starts, coverage, estimated, speeds, overall = align_chapter( verses, words, duration )
			timings[ chapter - 1 ] = starts

			flagged = []
			for i, verse in enumerate( verses ):
				if not verse:
					continue
				reasons = []
				if coverage[ i ] is not None and coverage[ i ] < 0.5:
					reasons.append( 'coverage %.0f%%' % ( coverage[ i ] * 100 ) )
				if estimated[ i ]:
					reasons.append( 'estimated' )
				speed = speeds[ [ j for j, s in enumerate( starts ) if s is not None ].index( i ) ] if starts[ i ] is not None else None
				if speed is not None and not ( 5 <= speed <= 35 ):
					reasons.append( 'speed %.0f chars/s' % speed )
				if reasons:
					flagged.append( { 'verse': i + 1, 'reasons': reasons } )

			checks = []
			candidates = [ i for i, s in enumerate( starts ) if s is not None and verses[ i ] ]
			for i in random.sample( candidates, min( args.verify, len( candidates ) ) ):
				ratio, heard, expected = snippet_starts_with_verse( model, audio, starts[ i ], verses[ i ] )
				checks.append( { 'verse': i + 1, 'start': starts[ i ], 'expected': expected, 'heard': heard, 'match': round( ratio, 2 ) } )

			entry = {
				'book': code, 'chapter': chapter, 'duration': round( duration, 1 ),
				'seconds': round( time.time() - began, 1 ), 'verses': sum( 1 for v in verses if v ),
				'timed': sum( 1 for s in starts if s is not None ), 'word_match': round( overall, 3 ),
				'flagged': flagged, 'checks': checks,
			}
			report.append( entry )
			print(
				f"{code} {chapter}: {entry['timed']}/{entry['verses']} verses timed, "
				f"{overall:.0%} of words matched, {len( flagged )} flagged, "
				f"{entry['duration']:.0f}s audio in {entry['seconds']:.0f}s",
				flush=True,
			)
			json.dump( timings, open( output_path, 'w' ) )
			json.dump( report, open( os.path.join( args.out, 'report.json' ), 'w' ), indent=1 )


if __name__ == '__main__':
	sys.exit( main() )
