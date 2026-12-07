(function (root) {
    function parseUtc(ts) {
        if (!ts) return null;
        // Check if string ends with timezone designator
        const tzMatch = ts.match(/(Z|[+-]\d{2}:?\d{2})$/i);
        if (tzMatch) {
            const d = new Date(ts);
            return isNaN(d.getTime()) ? null : d.getTime();
        } else {
            // No timezone, treat as UTC
            const d = new Date(ts + 'Z');
            return isNaN(d.getTime()) ? null : d.getTime();
        }
    }

    function elapsedAt(trip, i) {
        const point = trip.points[i];
        if (point.length >= 6 && typeof point[5] === 'number') {
            return point[5];
        } else {
            const n = trip.points.length;
            if (n <= 1) return 0;
            const duration = trip.duration_min * 60;
            return Math.round(i / (n - 1) * duration);
        }
    }

    function wallClockAt(trip, i) {
        const start = parseUtc(trip.start_timestamp);
        if (start === null) return null;
        return start + elapsedAt(trip, i) * 1000;
    }

    function formatClock(ms, timeZone) {
        if (ms === null || ms === undefined) return '--:--:--';
        const options = { timeZone, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' };
        if (timeZone === undefined) delete options.timeZone;
        return new Intl.DateTimeFormat('pt-BR', options).format(new Date(ms));
    }

    function formatDuration(seconds) {
        if (seconds < 60) return `${Math.floor(seconds)} s`;
        
        const totalMinutes = Math.round(seconds / 60);
        const hours = Math.floor(totalMinutes / 60);
        const minutes = totalMinutes % 60;
        
        if (hours >= 1 && minutes === 0) {
            return `${hours} h`;
        } else if (hours >= 1) {
            return `${hours} h ${minutes} min`;
        } else {
            return `${minutes} min`;
        }
    }

    // Entries that are not drives (trajectory source): footage while stopped or without GPS.
    const KIND_PREFIX = { stop: 'Parada · ', video: 'Vídeo sem GPS · ' };

    function tripTitle(trip, timeZone) {
        const prefix = KIND_PREFIX[trip.kind] || '';
        const start = parseUtc(trip.start_timestamp);
        if (start === null) return prefix + trip.label;

        const date = new Date(start);
        const weekday = new Intl.DateTimeFormat('pt-BR', { weekday: 'long', timeZone }).format(date);
        const hour = Number(new Intl.DateTimeFormat('en-US', { hour: 'numeric', hourCycle: 'h23', timeZone }).format(date));
        
        let period;
        if (hour >= 0 && hour < 5) {
            period = 'de madrugada';
        } else if (hour >= 5 && hour < 12) {
            period = 'de manhã';
        } else if (hour >= 12 && hour < 18) {
            period = 'à tarde';
        } else {
            period = 'à noite';
        }
        
        const weekdayCapitalized = weekday.charAt(0).toUpperCase() + weekday.slice(1);
        return `${prefix}${weekdayCapitalized} ${period}`;
    }

    function indexAtElapsed(trip, seconds) {
        const points = trip.points;
        if (points.length === 0) return -1;
        
        // Check if we have time offsets
        const hasOffsets = points[0].length >= 6 && typeof points[0][5] === 'number';
        
        if (hasOffsets) {
            // Binary search for the last offset <= seconds
            let left = 0;
            let right = points.length - 1;
            let result = 0;
            
            while (left <= right) {
                const mid = Math.floor((left + right) / 2);
                if (points[mid][5] <= seconds) {
                    result = mid;
                    left = mid + 1;
                } else {
                    right = mid - 1;
                }
            }
            
            return Math.min(result, points.length - 1);
        } else {
            // Use proportional approach
            const n = points.length;
            if (n <= 1) return 0;
            const duration = trip.duration_min * 60;
            const index = duration > 0 ? Math.round(seconds / duration * (n - 1)) : 0;
            return Math.max(0, Math.min(index, n - 1));
        }
    }

    function cumulativeKm(points) {
        if (!points || points.length === 0) return [];
        
        const R = 6371; // Earth radius in km
        const result = [0];
        
        for (let i = 1; i < points.length; i++) {
            const [lat1, lon1] = points[i - 1];
            const [lat2, lon2] = points[i];
            
            const dLat = (lat2 - lat1) * Math.PI / 180;
            const dLon = (lon2 - lon1) * Math.PI / 180;
            
            const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
                      Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
                      Math.sin(dLon / 2) * Math.sin(dLon / 2);
            
            const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
            const d = R * c;
            
            result.push(result[i - 1] + d);
        }
        
        return result;
    }

    function downsample(values, n, mode) {
        if (!values || values.length === 0) return [];
        if (n >= values.length) return [...values];
        
        const L = values.length;
        const result = [];
        
        for (let b = 0; b < n; b++) {
            const start = Math.floor(b * L / n);
            const end = Math.max(start + 1, Math.floor((b + 1) * L / n));
            
            if (start >= L) break;
            
            const segment = values.slice(start, end);
            
            if (mode === 'max') {
                result.push(Math.max(...segment));
            } else { // mean
                const sum = segment.reduce((acc, val) => acc + val, 0);
                result.push(sum / segment.length);
            }
        }
        
        return result;
    }

    function routeThumbPath(points, w, h, n) {
        if (!points || points.length === 0) return '';
        
        // Calculate mean latitude for projection
        let sumLat = 0;
        for (const [lat] of points) {
            sumLat += lat;
        }
        const meanLat = sumLat / points.length;
        const meanLatRad = meanLat * Math.PI / 180;
        
        // Equirectangular projection using mean latitude
        const projected = points.map(([lat, lon]) => [
            lon * Math.cos(meanLatRad),
            -lat
        ]);
        
        // Find bounds
        let minX = Infinity, maxX = -Infinity;
        let minY = Infinity, maxY = -Infinity;
        
        for (const [x, y] of projected) {
            minX = Math.min(minX, x);
            maxX = Math.max(maxX, x);
            minY = Math.min(minY, y);
            maxY = Math.max(maxY, y);
        }
        
        // Add margin
        const margin = 4;
        const width = maxX - minX;
        const height = maxY - minY;
        
        // Handle zero dimensions
        let scale;
        if (width === 0 && height === 0) {
            // Single point case
            scale = 1;
        } else if (width === 0) {
            // Vertical line
            scale = (h - 2 * margin) / height;
        } else if (height === 0) {
            // Horizontal line
            scale = (w - 2 * margin) / width;
        } else {
            // Normal case
            scale = Math.min((w - 2 * margin) / width, (h - 2 * margin) / height);
        }
        
        // Center and translate
        const offsetX = (w - scale * width) / 2 - minX * scale;
        const offsetY = (h - scale * height) / 2 - minY * scale;
        
        // Sample points uniformly
        const pathPoints = [];
        const step = (points.length - 1) / (n - 1);
        
        for (let k = 0; k < n; k++) {
            const index = Math.round(k * step);
            const [lat, lon] = points[index];
            const x = lon * Math.cos(meanLatRad);
            const y = -lat;
            const px = Math.round((x * scale + offsetX) * 10) / 10;
            const py = Math.round((y * scale + offsetY) * 10) / 10;
            pathPoints.push(`${k === 0 ? 'M' : 'L'} ${px} ${py}`);
        }
        
        return pathPoints.join(' ');
    }

    function decimalToDms(value, axis) {
        const absolute = Math.abs(value);
        const degrees = Math.floor(absolute);
        const minutesDecimal = (absolute - degrees) * 60;
        const minutes = Math.floor(minutesDecimal);
        const seconds = ((minutesDecimal - minutes) * 60).toFixed(2);
        const hemisphere = axis === 'lat' ? (value >= 0 ? 'N' : 'S') : (value >= 0 ? 'E' : 'W');
        return `${degrees}° ${minutes}' ${seconds}" ${hemisphere}`;
    }

    function buildGpx(points) {
        return '<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="DDpai" xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Trecho DDpai</name><trkseg>' + points.map(p => `<trkpt lat="${p[0]}" lon="${p[1]}"></trkpt>`).join('') + '</trkseg></trk></gpx>';
    }

    function buildKml(points) {
        return '<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><name>Trecho DDpai</name><LineString><coordinates>' + points.map(p => `${p[1]},${p[0]}`).join(' ') + '</coordinates></LineString></Placemark></Document></kml>';
    }

    const CHAPTER_SAMPLES = 300;
    const CLIMB_WINDOW_FRACTION = 0.2;
    const CLIMB_MIN_M = 250;
    const GAP_MIN_SECONDS = 30;

    // A viagem tem arquivo de vídeo de alguma câmera? Falso quando as gravações já foram sobrescritas (só trilha de GPS).
    function tripHasVideo(trip) {
        return Boolean(trip) && Boolean(trip.video_front || trip.video_rear);
    }

    // Há mapeamento fino ponto -> vídeo? Falso sem video_sync ou com status 'unavailable'.
    function hasFineSync(trip) {
        const sync = trip && trip.video_sync;
        return Boolean(sync) && sync.status !== 'unavailable';
    }

    // Índice resultante de avançar/recuar `seconds`; ao lado de uma lacuna de GPS
    // (próximo ponto além da janela) anda ao menos um índice na direção pedida.
    function nudgeIndex(trip, index, seconds) {
        const n = trip.points.length;
        if (n === 0) return 0;
        const last = n - 1;
        const next = indexAtElapsed(trip, elapsedAt(trip, index) + seconds);
        const target = Math.max(0, Math.min(next, last));
        if (target !== index || seconds === 0) return target;
        return Math.max(0, Math.min(index + (seconds > 0 ? 1 : -1), last));
    }

    function cameraGaps(trip, camera, minSeconds = GAP_MIN_SECONDS) {
        if (!hasFineSync(trip) || !trip['video_' + camera]) return [];
        const sync = trip.video_sync[camera];
        if (!sync) return [];

        const gaps = [];
        let start = null;
        for (let i = 0; i < sync.length; i++) {
            if (sync[i] === null && start === null) {
                start = i;
            } else if (sync[i] !== null && start !== null) {
                // Compute duration from GPS points
                const duration = elapsedAt(trip, i - 1) - elapsedAt(trip, start);
                if (duration >= minSeconds) {
                    gaps.push({startIndex: start, endIndex: i - 1});
                }
                start = null;
            }
        }
        if (start !== null) {
            // Compute duration from GPS points
            const duration = elapsedAt(trip, sync.length - 1) - elapsedAt(trip, start);
            if (duration >= minSeconds) {
                gaps.push({startIndex: start, endIndex: sync.length - 1});
            }
        }

        return gaps;
    }

    function deriveChapters(trip) {
        const points = trip.points;
        const n = points.length;
        if (n === 0) return [];

        const chapters = [
            {type: 'start', index: 0, title: 'Partida'}
        ];

        // Stop chapters
        if (trip.idle_segments) {
            for (const seg of trip.idle_segments) {
                chapters.push({
                    type: 'stop',
                    index: seg.start_index,
                    endIndex: seg.end_index,
                    title: `Parada de ${Math.round(seg.duration_s / 60)} min`
                });
            }
        }

        // Max speed chapter
        let maxSpeed = -Infinity;
        let maxIndex = -1;
        for (let i = 0; i < n; i++) {
            const speed = points[i][2];
            if (speed > maxSpeed) {
                maxSpeed = speed;
                maxIndex = i;
            }
        }
        if (maxIndex !== -1) {
            chapters.push({
                type: 'max',
                index: maxIndex,
                title: `Velocidade máxima ${Math.round(maxSpeed)} km/h`
            });
        }

        // Climb/descent chapters
        const altitudes = points.map(p => p[3]);
        const alt = downsample(altitudes, CHAPTER_SAMPLES, 'mean');
        const W = Math.round(alt.length * CLIMB_WINDOW_FRACTION);
        let bestUp = {g: 0}, bestDown = {g: 0};
        for (let i = 0; i + W < alt.length; i++) {
            const g = alt[i + W] - alt[i];
            if (g > bestUp.g) bestUp = {g, i};
            if (-g > bestDown.g) bestDown = {g: -g, i};
        }
        const refine = (b, up) => {
            let i0 = b.i, i1 = b.i + W;
            for (let k = b.i; k <= b.i + W; k++) { 
                if (up ? alt[k] < alt[i0] : alt[k] > alt[i0]) i0 = k; 
            }
            i1 = i0; 
            for (let k = i0; k <= b.i + W; k++) { 
                if (up ? alt[k] > alt[i1] : alt[k] < alt[i1]) i1 = k; 
            }
            return {from: i0, to: i1, m: Math.abs(alt[i1] - alt[i0])};
        };
        if (bestUp.g > CLIMB_MIN_M) {
            const r = refine(bestUp, true);
            const fromIndex = Math.round(r.from * (n - 1) / (alt.length - 1));
            const toIndex = Math.round(r.to * (n - 1) / (alt.length - 1));
            chapters.push({
                type: 'climb',
                index: fromIndex,
                endIndex: toIndex,
                title: `Subida de ${(Math.round(r.m/10)*10).toLocaleString('pt-BR')} m`,
                detail: `De ${Math.round(alt[r.from])} m a ${Math.round(alt[r.to])} m`
            });
        }
        if (bestDown.g > CLIMB_MIN_M) {
            const r = refine(bestDown, false);
            const fromIndex = Math.round(r.from * (n - 1) / (alt.length - 1));
            const toIndex = Math.round(r.to * (n - 1) / (alt.length - 1));
            chapters.push({
                type: 'descent',
                index: fromIndex,
                endIndex: toIndex,
                title: `Descida de ${(Math.round(r.m/10)*10).toLocaleString('pt-BR')} m`,
                detail: `De ${Math.round(alt[r.from])} m a ${Math.round(alt[r.to])} m`
            });
        }

        // Gap chapters
        const frontGaps = cameraGaps(trip, 'front', GAP_MIN_SECONDS);
        for (const gap of frontGaps) {
            chapters.push({
                type: 'gap',
                index: gap.startIndex,
                endIndex: gap.endIndex,
                title: 'Sem vídeo dianteiro'
            });
        }
        const rearGaps = cameraGaps(trip, 'rear', GAP_MIN_SECONDS);
        for (const gap of rearGaps) {
            chapters.push({
                type: 'gap',
                index: gap.startIndex,
                endIndex: gap.endIndex,
                title: 'Sem vídeo traseiro'
            });
        }

        // End chapter
        chapters.push({type: 'end', index: n - 1, title: 'Chegada'});

        // Sort by index (stable sort)
        chapters.sort((a, b) => a.index - b.index);

        return chapters;
    }

    const api = {
        parseUtc,
        elapsedAt,
        wallClockAt,
        formatClock,
        formatDuration,
        tripTitle,
        indexAtElapsed,
        cumulativeKm,
        downsample,
        routeThumbPath,
        decimalToDms,
        buildGpx,
        buildKml,
        cameraGaps,
        hasFineSync,
        tripHasVideo,
        nudgeIndex,
        deriveChapters
    };
    
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.TripModel = api;
})(typeof window === 'undefined' ? globalThis : window);
