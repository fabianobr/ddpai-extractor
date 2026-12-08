from src.sharing.manifest import PREFIX
from typing import Any, Dict, List, Tuple
import copy


TRIP_FIELDS = ('label', 'date', 'duration_min', 'distance_km', 'max_speed', 'avg_speed', 'points', 'idle_segments', 'video_duration_s', 'start_timestamp', 'video_sync', 'video_status', 'kind', 'position_source', 'estimated_points')


def data_key(entry: Dict[str, Any]) -> str:
    """Return the data key for an entry."""
    return '{prefix}/{sid}.json'.format(prefix=PREFIX[entry['visibility']], sid=entry['share_id'])


def video_key(entry: Dict[str, Any], camera: str) -> str:
    """Return the video key for a camera in an entry."""
    return '{prefix}/v/{sid}_{camera}.mp4'.format(prefix=PREFIX[entry['visibility']], sid=entry['share_id'], camera=camera)


def _has_title(entry: Dict[str, Any]) -> bool:
    """Return True when the entry carries a non-empty owner title."""
    return isinstance(entry.get('title'), str) and entry['title'] != ''


def sanitize_trip(trip: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize a trip for sharing, copying only allowed fields and adding video paths."""
    result = {}

    # Copy allowed fields from trip
    for field in TRIP_FIELDS:
        if field in trip:
            result[field] = copy.deepcopy(trip[field])

    # Add id from entry
    result['id'] = entry['share_id']

    # Set label based on title or original label
    result['label'] = entry['title'] if entry.get('title') is not None else trip.get('label')
    if _has_title(entry):
        result['title'] = entry['title']

    # Set video paths
    result['video_front'] = video_key(entry, 'front') if 'front' in entry['cameras'] else None
    result['video_rear'] = video_key(entry, 'rear') if 'rear' in entry['cameras'] else None

    # Set video_status based on cameras
    cameras = set(entry['cameras'])
    if 'front' in cameras and 'rear' in cameras:
        result['video_status'] = trip.get('video_status')
    elif 'front' in cameras:
        result['video_status'] = 'no_rear'
    elif 'rear' in cameras:
        result['video_status'] = 'no_front'
    else:
        result['video_status'] = 'no_videos'

    # Handle video_sync
    if 'video_sync' in trip:
        result['video_sync'] = copy.deepcopy(trip['video_sync'])
        if 'front' not in entry['cameras']:
            result['video_sync']['front'] = None
        if 'rear' not in entry['cameras']:
            result['video_sync']['rear'] = None

    return result


def entry_document(trip: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """Create a document for an entry."""
    document = {'version': 1, 'trips': [sanitize_trip(trip, entry)]}
    if entry.get('expires_at') is not None:
        # In the body (not only in the object metadata) so that changing it changes the digest.
        document['expires_at'] = entry['expires_at']
    return document


def index_item(trip: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """Create an index item for a trip and entry."""
    item = {
        'id': entry['share_id'],
        'visibility': entry['visibility'],
        'data': data_key(entry),
        'label': entry['title'] if entry.get('title') is not None else trip.get('label'),
        'date': trip.get('date'),
        'start_timestamp': trip.get('start_timestamp'),
        'duration_min': trip.get('duration_min'),
        'distance_km': trip.get('distance_km'),
        'kind': trip.get('kind', 'trip'),
        'cameras': list(entry['cameras']),
    }
    if _has_title(entry):
        item['title'] = entry['title']
    return item


def build_private_index(pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]]) -> Dict[str, Any]:
    """Build a private index from pairs of trips and entries."""
    items = [index_item(trip, entry) for trip, entry in pairs]
    # Sort by start_timestamp, newest first; missing timestamps go last
    items.sort(key=lambda x: x['start_timestamp'] or '', reverse=True)
    return {'version': 1, 'trips': items}
