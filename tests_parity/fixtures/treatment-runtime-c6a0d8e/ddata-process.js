  ddata.processRawDataForRuntime = (data) => {
    // Deep clone the data using JSON operations - this data should be pure JSON without Date objects or functions
    let obj = JSON.parse(JSON.stringify(data));

    Object.keys(obj).forEach(key => {
      if (typeof obj[key] === 'object' && obj[key]) {
        if (Object.prototype.hasOwnProperty.call(obj[key], '_id') && obj[key]._id != null) {
          obj[key]._id = obj[key]._id.toString();
        }
        if (Object.prototype.hasOwnProperty.call(obj[key], 'created_at')
            && !Object.prototype.hasOwnProperty.call(obj[key], 'mills')) {
          obj[key].mills = new Date(obj[key].created_at).getTime();
        }
        if (Object.prototype.hasOwnProperty.call(obj[key], 'sysTime')
            && !Object.prototype.hasOwnProperty.call(obj[key], 'mills')) {
          obj[key].mills = new Date(obj[key].sysTime).getTime();
        }
        if (Object.prototype.hasOwnProperty.call(obj[key], 'durationInMilliseconds')
            && !Object.prototype.hasOwnProperty.call(obj[key], 'duration')) {
          var durationInMilliseconds = Number(obj[key].durationInMilliseconds) || 0;
          if (durationInMilliseconds > 0) {
            obj[key].duration = Math.round(durationInMilliseconds / 60000);
          }
        }
        if (!Object.prototype.hasOwnProperty.call(obj[key], 'endmills') || obj[key].endmills == null) {
          var baseMills = Number(obj[key].mills);
          if (Number.isFinite(baseMills)) {
            obj[key].mills = baseMills;
            if (Object.prototype.hasOwnProperty.call(obj[key], 'durationInMilliseconds')) {
              var endmillsDuration = Number(obj[key].durationInMilliseconds) || 0;
              if (endmillsDuration > 0) {
                obj[key].endmills = baseMills + endmillsDuration;
              }
            } else if (Object.prototype.hasOwnProperty.call(obj[key], 'duration')) {
              obj[key].endmills = baseMills + times.mins(Number(obj[key].duration) || 0).msecs;
            }
          }
        }
      }
    });

    return obj;
  };
